"""任务片段（Task Episode）事实层：结果判定、过程统计与规则归因。

单一权威入口——助手链路在消息收口处调用 `TaskEpisodeService.persist_for_message`，
离线阶段（纠正回填、重问检测）也通过本模块的纯函数复用同一套判定口径。

设计：docs/superpowers/plans/2026-10-24-quality-signal-layer-p0.md
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from injector import inject

from internal.core.agent.entities.queue_entity import QueueEvent
from internal.model.task_episode import TaskEpisode
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

# 判定枚举（与迁移/前端约定一致，禁止在别处另写一套）
OUTCOME_PENDING = "pending"
OUTCOME_RESOLVED = "resolved"
OUTCOME_UNRESOLVED = "unresolved"
OUTCOME_FAILED = "failed"
OUTCOME_ABANDONED = "abandoned"

END_REASON_ERROR = "error"
END_REASON_TIMEOUT = "timeout"
END_REASON_USER_STOP = "user_stop"
END_REASON_CLIENT_DISCONNECT = "client_disconnect"
END_REASON_EMPTY_ANSWER = "empty_answer"
END_REASON_BLOCKED = "blocked"

ATTRIBUTION_CAPABILITY_GAP = "capability_gap"
ATTRIBUTION_TOOL_FAILURE = "tool_failure"
ATTRIBUTION_EXECUTION_INSTABILITY = "execution_instability"
ATTRIBUTION_RESULT_UNACCEPTABLE = "result_unacceptable"

# LLM 归因的完整枚举（规则归因只产出其中一部分；其余留给离线分类器）
ATTRIBUTION_VALUES = frozenset(
    {
        ATTRIBUTION_CAPABILITY_GAP,
        ATTRIBUTION_TOOL_FAILURE,
        "tool_misuse",
        "context_gap",
        "intent_misread",
        ATTRIBUTION_EXECUTION_INSTABILITY,
        ATTRIBUTION_RESULT_UNACCEPTABLE,
        "user_misuse",
        "new_requirement",
    }
)

# 计入「工具失败」的审计 decision（blocked/cancelled 是未执行，unknown 是无证据）
_TOOL_FAILURE_DECISIONS = frozenset({"failed", "timeout", "interrupted", "error"})
_TOOL_BLOCKED_DECISIONS = frozenset({"blocked", "cancelled"})

_SIGNATURE_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_TIMEOUT_HINTS = ("timeout", "timed out", "超时", "deadline")

QUERY_EXCERPT_LIMIT = 500
SIGNATURE_LIMIT = 255

# 重问检测参数（离线巩固阶段调用，不阻塞对话）
REPEAT_WINDOW_DAYS = 30
REPEAT_MAX_EPISODES = 200
REPEAT_SIMILARITY_THRESHOLD = 0.9
REPEAT_MAX_GAP_HOURS = 24


def cosine_similarity(left, right) -> float:
    """余弦相似度；任一向量为空/维度不一致返回 0（视为不可比）。"""
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(x * y for x, y in zip(left, right))
    left_norm = math.sqrt(sum(x * x for x in left))
    right_norm = math.sqrt(sum(y * y for y in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)


def normalize_task_signature(query: str, *, limit: int = SIGNATURE_LIMIT) -> str:
    """把 query 归一化为任务指纹（去空白/标点、统一小写、截断）。

    P0 用文本指纹做同簇粗聚合；P1 升级为向量后本函数仍作为展示/兜底字段。
    """
    text = str(query or "").strip().lower()
    if not text:
        return ""
    normalized = _SIGNATURE_PUNCT_RE.sub("", text)
    return normalized[:limit]


def resolve_message_outcome(
    *,
    status: str,
    answer: str,
    has_answer_event: bool,
    blocked_subtasks: int = 0,
    subtask_total: int = 0,
    client_disconnected: bool = False,
) -> tuple[str, str]:
    """判定一条消息的终态。

    只写有证据的结论：正常结束返回 ``pending``（等纠正/重问/回访回填），
    绝不因为「没报错」就判成功。
    """
    if client_disconnected:
        return OUTCOME_ABANDONED, END_REASON_CLIENT_DISCONNECT

    normalized_status = str(status or "").strip().lower()
    if normalized_status == "error":
        return OUTCOME_FAILED, END_REASON_ERROR
    if normalized_status == "timeout":
        return OUTCOME_FAILED, END_REASON_TIMEOUT
    if normalized_status == "stop":
        return OUTCOME_ABANDONED, END_REASON_USER_STOP

    if not str(answer or "").strip() and not has_answer_event:
        return OUTCOME_FAILED, END_REASON_EMPTY_ANSWER
    if subtask_total > 0 and blocked_subtasks >= subtask_total:
        return OUTCOME_FAILED, END_REASON_BLOCKED
    return OUTCOME_PENDING, ""


def infer_attribution(
    *,
    outcome: str,
    end_reason: str,
    error_text: str = "",
    tool_calls: int = 0,
    tool_failures: int = 0,
    blocked_reason: str = "",
) -> str:
    """规则归因（P0）。无法判定时返回空串，留给离线 LLM 归因。

    优先级：结果被拒 > 执行稳定性 > 工具失败 > 能力缺失。
    """
    if outcome in (OUTCOME_RESOLVED, OUTCOME_PENDING):
        return ""
    if end_reason == END_REASON_CLIENT_DISCONNECT:
        # 用户主动离开不是 Agent 的失败，不归因
        return ""
    if end_reason == END_REASON_USER_STOP:
        return ""

    combined = f"{error_text or ''} {blocked_reason or ''}".lower()
    if any(hint in combined for hint in _TIMEOUT_HINTS):
        return ATTRIBUTION_EXECUTION_INSTABILITY
    if end_reason in (END_REASON_TIMEOUT, END_REASON_EMPTY_ANSWER):
        return ATTRIBUTION_EXECUTION_INSTABILITY
    if tool_calls > 0 and tool_failures / tool_calls >= 0.5:
        return ATTRIBUTION_TOOL_FAILURE
    if end_reason == END_REASON_BLOCKED:
        return ATTRIBUTION_CAPABILITY_GAP
    return ""


def count_tool_stats(agent_thoughts) -> tuple[int, int, int]:
    """统计工具调用总数 / 失败数 / 被拦截数（按 event_id 去重）。"""
    progress: dict[str, tuple[str, str]] = {}
    actions: dict[str, str] = {}
    for item in agent_thoughts or []:
        event_val = getattr(item, "event", None)
        event_name = event_val.value if hasattr(event_val, "value") else str(event_val or "")
        event_id = str(getattr(item, "id", "") or "")
        if not event_id:
            continue
        tool_input = getattr(item, "tool_input", None)
        payload = tool_input if isinstance(tool_input, dict) else {}
        if event_name == QueueEvent.AGENT_PROGRESS.value:
            progress_payload = payload.get("progress")
            if isinstance(progress_payload, dict):
                status = str(progress_payload.get("status") or "").strip().lower()
                reason = str(progress_payload.get("reason") or "").strip().lower()
                if status == "success":
                    progress[event_id] = ("success", reason)
                elif status == "error":
                    decision = reason if reason in {"blocked", "cancelled", "timeout", "interrupted"} else "failed"
                    progress[event_id] = (decision, reason or "error")
        elif event_name in (QueueEvent.AGENT_ACTION.value, QueueEvent.DATASET_RETRIEVAL.value):
            actions[event_id] = str(getattr(item, "tool", "") or event_name)

    calls = len(actions)
    failures = 0
    blocked = 0
    for event_id in actions:
        decision = progress.get(event_id, ("unknown", ""))[0]
        if decision in _TOOL_FAILURE_DECISIONS:
            failures += 1
        elif decision in _TOOL_BLOCKED_DECISIONS:
            blocked += 1
    return calls, failures, blocked


def collect_executed_agent_ids(routing_decision: dict | None) -> list[str]:
    """从编排计划中取出实际分配的子 Agent id。

    历史数据里 `agent_id` 可能是任务标识（t1/t2），只接受合法 UUID；
    `failed/abandoned` 的任务同样计入（质量门禁需要失败样本）。
    """
    summary = (routing_decision or {}).get("task_plan_summary")
    if not isinstance(summary, dict):
        return []
    result: list[str] = []
    for agent in summary.get("agents") or []:
        if not isinstance(agent, dict):
            continue
        raw = str(agent.get("agent_id") or "").strip()
        if not raw or raw in result:
            continue
        try:
            UUID(raw)
        except (ValueError, TypeError, AttributeError):
            continue
        result.append(raw)
    return result


def count_subtasks(agent_thoughts, routing_decision: dict | None) -> tuple[int, int]:
    """统计子任务总数 / 失败数（尽力而为，缺失字段由调用方保留 0）。"""
    planned = 0
    summary = (routing_decision or {}).get("task_plan_summary")
    if isinstance(summary, dict):
        agents = summary.get("agents")
        if isinstance(agents, list):
            planned = len(agents)

    failed = 0
    seen: set[str] = set()
    for item in agent_thoughts or []:
        event_val = getattr(item, "event", None)
        event_name = event_val.value if hasattr(event_val, "value") else str(event_val or "")
        if event_name != QueueEvent.SUBTASK_COMPLETED.value:
            continue
        subtask_id = str(getattr(item, "id", "") or "")
        if subtask_id in seen:
            continue
        seen.add(subtask_id)
        tool_input = getattr(item, "tool_input", None)
        payload = tool_input if isinstance(tool_input, dict) else {}
        progress_payload = payload.get("progress")
        if isinstance(progress_payload, dict) and str(progress_payload.get("status") or "") == "error":
            failed += 1
    total = max(planned, len(seen))
    return total, failed


def build_episode_payload(
    *,
    account_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    app_id: UUID | None,
    app_config_id: UUID | None,
    invoke_from: str,
    query: str,
    answer: str,
    status: str,
    error_text: str,
    latency_ms: int,
    total_token_count: int,
    total_price: float,
    agent_thoughts,
    routing_decision: dict | None,
    client_disconnected: bool = False,
) -> dict[str, Any]:
    """构建 task_episode 行数据（纯函数，便于单测与离线复用）。"""
    has_answer_event = any(
        (getattr(item, "event", None).value if hasattr(getattr(item, "event", None), "value") else str(getattr(item, "event", "") or ""))
        == QueueEvent.AGENT_MESSAGE.value
        for item in (agent_thoughts or [])
    )
    tool_calls, tool_failures, tool_blocked = count_tool_stats(agent_thoughts)
    subtask_total, subtask_failed = count_subtasks(agent_thoughts, routing_decision)
    outcome, end_reason = resolve_message_outcome(
        status=status,
        answer=answer,
        has_answer_event=has_answer_event,
        blocked_subtasks=subtask_failed,
        subtask_total=subtask_total,
        client_disconnected=client_disconnected,
    )
    attribution = infer_attribution(
        outcome=outcome,
        end_reason=end_reason,
        error_text=error_text,
        tool_calls=tool_calls,
        tool_failures=tool_failures,
    )
    category = ""
    if isinstance(routing_decision, dict):
        category = str(routing_decision.get("intent") or "").strip()
    return {
        "account_id": account_id,
        "conversation_id": conversation_id,
        "message_id": message_id,
        "app_id": app_id,
        "app_config_id": app_config_id,
        "invoke_from": str(invoke_from or "")[:64],
        "task_category": category[:64],
        "task_signature": normalize_task_signature(query),
        "outcome": outcome,
        "end_reason": end_reason,
        "attribution": attribution,
        "tool_calls": tool_calls,
        "tool_failures": tool_failures,
        "tool_blocked": tool_blocked,
        "subtask_total": subtask_total,
        "subtask_failed": subtask_failed,
        "latency_ms": max(int(latency_ms or 0), 0),
        "total_token_count": max(int(total_token_count or 0), 0),
        "total_price": total_price or 0,
        "user_reaction": {},
        "agent_ids": collect_executed_agent_ids(routing_decision),
        "query_excerpt": str(query or "")[:QUERY_EXCERPT_LIMIT],
    }


@inject
@dataclass
class TaskEpisodeService(BaseService):
    db: SQLAlchemy

    def persist_for_message(
        self,
        *,
        account_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        app_id: UUID | None,
        app_config_id: UUID | None = None,
        invoke_from: str = "",
        query: str = "",
        answer: str = "",
        status: str = "",
        error_text: str = "",
        latency_ms: int = 0,
        total_token_count: int = 0,
        total_price: float = 0,
        agent_thoughts=None,
        routing_decision: dict | None = None,
        client_disconnected: bool = False,
    ) -> TaskEpisode | None:
        """按 message_id 幂等写入（重复调用覆盖，不产生第二行）。"""
        payload = build_episode_payload(
            account_id=account_id,
            conversation_id=conversation_id,
            message_id=message_id,
            app_id=app_id,
            app_config_id=app_config_id,
            invoke_from=invoke_from,
            query=query,
            answer=answer,
            status=status,
            error_text=error_text,
            latency_ms=latency_ms,
            total_token_count=total_token_count,
            total_price=total_price,
            agent_thoughts=agent_thoughts,
            routing_decision=routing_decision,
            client_disconnected=client_disconnected,
        )
        existing = (
            self.db.session.query(TaskEpisode)
            .filter(TaskEpisode.message_id == message_id)
            .first()
        )
        if existing is not None:
            episode = self.update(existing, **payload)
        else:
            episode = self.create(TaskEpisode, **payload)
        self._record_capability_gap(episode)
        self._bump_source_skill_usage(episode)
        return episode

    def _bump_source_skill_usage(self, episode: TaskEpisode | None) -> None:
        """App 执行 → 来源技能的真实使用计数（Skill ↔ App 闭环）。

        只对由涌现技能沉淀的 App（agent_metadata.source_skill_ids 非空）生效；
        计 Redis 实时 hash，由每小时 flush 合并到 Neo4j。失败静默，不影响任务。
        """
        if episode is None or episode.app_id is None:
            return
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.entity.agent_entity import normalize_agent_metadata
            from internal.model import App
            from internal.service.memory.skill_emergence import SkillEmergence

            app = self.db.session.get(App, episode.app_id)
            if app is None:
                return
            skill_ids = normalize_agent_metadata(app.agent_metadata).get(
                "source_skill_ids"
            ) or []
            if not skill_ids:
                return
            owner_key = MemoryOwnerKey.for_user(episode.account_id).to_key()
            emergence = SkillEmergence()
            for skill_id in skill_ids:
                if str(skill_id).strip():
                    emergence.bump_use(owner_key, str(skill_id))
        except Exception:
            logger.warning(
                "App 来源技能使用计数失败 episode=%s", getattr(episode, "id", ""), exc_info=True
            )

    def _record_capability_gap(self, episode: TaskEpisode | None) -> None:
        """把 `attribution=capability_gap` 的片段写成能力缺口事件（幂等）。

        此前该归因只用于质量看板，`mine_repeated_tasks` 完全不读——导致「反复因缺
        工具失败」不会转化为任何获取动作。这里补上唯一落库点。
        """
        if episode is None or str(episode.attribution or "") != "capability_gap":
            return
        try:
            from internal.model import CapabilityGapEvent
            from internal.service.tool_acquisition_service import ToolAcquisitionService

            exists = (
                self.db.session.query(CapabilityGapEvent.id)
                .filter(CapabilityGapEvent.task_episode_id == episode.id)
                .first()
            )
            if exists is not None:
                return
            evidence = {
                "task_category": str(getattr(episode, "task_category", "") or ""),
                "task_signature": str(getattr(episode, "task_signature", "") or ""),
                "subtask_total": int(getattr(episode, "subtask_total", 0) or 0),
                "subtask_failed": int(getattr(episode, "subtask_failed", 0) or 0),
                "tool_failures": int(getattr(episode, "tool_failures", 0) or 0),
                "tool_blocked": int(getattr(episode, "tool_blocked", 0) or 0),
            }
            # Skill→Tool 证据链：把缺口关联到该任务签名对应的涌现技能（若有）
            try:
                from internal.entity.memory_owner_entity import MemoryOwnerKey
                from internal.service.memory.skill_emergence import SkillEmergence

                owner_key = MemoryOwnerKey.for_user(episode.account_id).to_key()
                evidence.update(
                    SkillEmergence().skill_gap_evidence(
                        owner_key, str(getattr(episode, "task_signature", "") or "")
                    )
                )
            except Exception:
                logger.debug("技能缺口证据附加失败", exc_info=True)
            ToolAcquisitionService(self.db.session).record_gap(
                capability_descriptor=episode.query_excerpt or episode.end_reason or "capability_gap",
                source="capability_gap_attribution",
                account_id=episode.account_id,
                conversation_id=episode.conversation_id,
                message_id=episode.message_id,
                task_episode_id=episode.id,
                reason=str(episode.end_reason or ""),
                evidence=evidence,
            )
        except Exception:
            logger.warning("能力缺口事件写入失败 episode=%s", getattr(episode, "id", ""), exc_info=True)
        return self.create(TaskEpisode, **payload)

    def mark_user_reaction(
        self,
        *,
        message_id: UUID,
        reaction: dict,
        outcome: str | None = None,
        attribution: str | None = None,
    ) -> TaskEpisode | None:
        """把后续信号（纠正/重问/停止/反馈）回填到对应 episode。

        `outcome` 允许在 pending / resolved / unresolved 三者之间转换——
        用户改评（误点踩后点赞）必须能恢复 resolved；已经 failed/abandoned 的
        记录保留原判定（失败原因不应被后续反馈抹掉），此时只补 user_reaction。
        """
        episode = (
            self.db.session.query(TaskEpisode)
            .filter(TaskEpisode.message_id == message_id)
            .first()
        )
        if episode is None:
            return None
        merged = dict(episode.user_reaction or {})
        merged.update(reaction or {})
        updates: dict[str, Any] = {"user_reaction": merged}
        current_outcome = str(episode.outcome or "")
        mutable = {OUTCOME_PENDING, OUTCOME_RESOLVED, OUTCOME_UNRESOLVED}
        if outcome and current_outcome in mutable:
            updates["outcome"] = outcome
            if attribution is not None:
                updates["attribution"] = attribution
        self.update(episode, **updates)
        return episode

    def detect_repeats(
        self,
        *,
        account_id: UUID | str | None = None,
        window_days: int = REPEAT_WINDOW_DAYS,
        max_episodes: int = REPEAT_MAX_EPISODES,
        similarity_threshold: float = REPEAT_SIMILARITY_THRESHOLD,
        max_gap_hours: int = REPEAT_MAX_GAP_HOURS,
    ) -> dict[str, int]:
        """重问检测：同一账号短时间内用相似说法再问 → 前一条判为未解决。

        替代字符集合重叠（`TaskDedupService._similarity`）——换说法重问在字面上
        几乎不重叠，只有 embedding 能识别。只处理 pending/resolved，已判定失败
        的记录保留原归因；embedding 不可用时静默降级。
        """
        try:
            from app.http.app import injector
            from internal.service.embeddings_service import EmbeddingsService
        except Exception as exc:  # 依赖不可用：降级，不影响巩固其它阶段
            return {"scanned": 0, "repeated": 0, "error": str(exc)}

        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=max(window_days, 1))
        query = self.db.session.query(TaskEpisode).filter(
            TaskEpisode.created_at >= cutoff,
            TaskEpisode.task_signature != "",
            TaskEpisode.outcome.in_((OUTCOME_PENDING, OUTCOME_RESOLVED)),
        )
        if account_id:
            query = query.filter(TaskEpisode.account_id == account_id)
        episodes = query.order_by(TaskEpisode.created_at.asc()).limit(max(max_episodes, 2)).all()
        if len(episodes) < 2:
            return {"scanned": len(episodes), "repeated": 0}

        try:
            embeddings = injector.get(EmbeddingsService).embeddings
        except Exception as exc:
            return {"scanned": len(episodes), "repeated": 0, "error": str(exc)}

        vectors: dict[str, list] = {}
        for text in {episode.task_signature for episode in episodes}:
            if not text:
                continue
            try:
                vectors[text] = embeddings.embed_query(text)
            except Exception:
                continue

        # 按账号分组：跨账号相邻不是「同一用户重问」
        groups: dict[str, list] = {}
        for episode in episodes:
            groups.setdefault(str(episode.account_id), []).append(episode)

        repeated = 0
        gap_limit = max(max_gap_hours, 1) * 3600
        for group in groups.values():
            group.sort(key=lambda item: item.created_at)
            previous = None
            for episode in group:
                current_vector = vectors.get(episode.task_signature)
                if previous is not None and current_vector:
                    previous_vector = vectors.get(previous.task_signature)
                    if previous_vector:
                        gap = (episode.created_at - previous.created_at).total_seconds()
                        if 0 <= gap <= gap_limit and (
                            cosine_similarity(previous_vector, current_vector)
                            >= similarity_threshold
                        ):
                            reaction = dict(previous.user_reaction or {})
                            if not reaction.get("repeated"):
                                reaction["repeated"] = True
                                reaction["repeated_by_message_id"] = str(episode.message_id)
                                reaction["repeated_at"] = datetime.now(UTC).isoformat()
                                self.update(
                                    previous,
                                    user_reaction=reaction,
                                    outcome=OUTCOME_UNRESOLVED,
                                    attribution=ATTRIBUTION_RESULT_UNACCEPTABLE,
                                )
                                repeated += 1
                previous = episode

        return {
            "scanned": len(episodes),
            "repeated": repeated,
            "embedded": len(vectors),
        }

    def attribute_failures(
        self,
        *,
        account_id: UUID | str,
        max_items: int = 5,
    ) -> dict[str, int]:
        """对仍无归因的失败片段做 LLM 归因（离线、限量、失败静默）。

        只处理 `failed/unresolved` 且 `attribution=''` 的样本；LLM 返回不在
        固定枚举内、解析失败或超时都跳过，不写垃圾。
        """
        import json

        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.llm_activity_probe import (
            LLMActivityProbe,
            LLMActivityTimeoutError,
        )
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        limit = max(1, min(int(max_items or 5), 20))
        episodes = (
            self.db.session.query(TaskEpisode)
            .filter(
                TaskEpisode.account_id == account_id,
                TaskEpisode.outcome.in_((OUTCOME_FAILED, OUTCOME_UNRESOLVED)),
                TaskEpisode.attribution == "",
            )
            .order_by(TaskEpisode.created_at.desc())
            .limit(limit)
            .all()
        )
        if not episodes:
            return {"scanned": 0, "attributed": 0}

        template = SystemPromptLibraryService().get_prompt_or_default(
            "task_failure_attribution"
        )
        attributed = 0
        for episode in episodes:
            try:
                llm = LanguageModelService.get_feature_model("quality_attribution")
                prompt = template.format(**self._attribution_input(episode))
                result = LLMActivityProbe.invoke_with_probe(
                    llm, prompt, feature_key="quality_attribution"
                )
                content = getattr(result, "content", None)
                if content is None:
                    content = str(result)
                parsed = json.loads(str(content).strip())
                attribution = str(parsed.get("attribution") or "").strip()
                if attribution not in ATTRIBUTION_VALUES:
                    continue
                self.update(episode, attribution=attribution)
                attributed += 1
            except (LLMActivityTimeoutError, json.JSONDecodeError, TypeError, KeyError):
                continue
            except Exception:
                logger.warning("attribute_failures: 归因失败", exc_info=True)
                continue
        return {"scanned": len(episodes), "attributed": attributed}

    @staticmethod
    def _attribution_input(episode) -> dict[str, Any]:
        import json

        return {
            "query": str(getattr(episode, "query_excerpt", "") or "")[:300],
            "outcome": str(getattr(episode, "outcome", "") or ""),
            "end_reason": str(getattr(episode, "end_reason", "") or ""),
            "tool_calls": int(getattr(episode, "tool_calls", 0) or 0),
            "tool_failures": int(getattr(episode, "tool_failures", 0) or 0),
            "tool_blocked": int(getattr(episode, "tool_blocked", 0) or 0),
            "user_reaction": json.dumps(
                getattr(episode, "user_reaction", {}) or {}, ensure_ascii=False
            ),
        }
