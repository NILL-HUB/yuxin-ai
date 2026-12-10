"""垂直 App 自进化（指挥官 = 小钰 的能力沉淀管线）。

职责：
1. 从 `TaskEpisode` 识别「用户反复执行的确定性任务」（按 task_signature 聚类）；
2. 为无对应 App 的簇生成**完整**垂直 App 草稿（提示词 / 工具 / 知识库 / 模型 /
   画像），走提案审批后成为平台 App；
3. 对已由进化创建的平台 App，持续按新样本补齐/优化配置（`evolve_platform_agent`，
   质量门禁 + 版本回滚）。

边界：
- 只操作 App 层，绝不把临时子代理落成 App；
- 只自动进化 `agent_metadata.evolution_managed=true` 的平台 App，不碰人工维护的
  App 与系统内置 App；
- 草稿拼不齐（无有效提示词）时只记状态、不建空壳；
- LLM 不可用时使用确定性兜底草稿（模板提示词 + 关键词匹配工具），仍要求可运行。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from injector import inject
from sqlalchemy import case, func

from internal.entity.agent_entity import normalize_agent_metadata
from internal.model.agent_evolution_state import AgentEvolutionState
from internal.model.knowledge import KnowledgeBase
from internal.model.resource_pool_entity import ResourcePoolConfig
from internal.model.task_episode import TaskEpisode
from internal.service.base_service import BaseService
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

FEATURE_KEY = "agent_evolution"
PROMPT_KEY = "vertical_agent_draft_prompt"

DEFAULT_DAYS = 30
DEFAULT_MIN_COUNT = 3
MAX_CLUSTERS_PER_RUN = 8
MAX_PROPOSALS_PER_RUN = 3
MAX_EVOLUTIONS_PER_RUN = 3
EVOLVE_MIN_NEW_SAMPLES = 3
EVOLVE_COOLDOWN = timedelta(days=3)
DUPLICATE_THRESHOLD = 0.9
MAX_TOOL_CANDIDATES = 8
TOOL_CATALOG_LIMIT = 120
MAX_LLM_DRAFTS_PER_DAY = 20

_TRIVIAL_SIGNATURES = {
    "hi",
    "hello",
    "hey",
    "ok",
    "okay",
    "你好",
    "您好",
    "收到",
    "在吗",
    "谢谢",
    "test",
    "测试",
}

_CATEGORY_LABELS = {
    "data": "数据分析",
    "office": "办公文档",
    "coding": "代码助手",
    "research": "研究检索",
    "customer_service": "客服助手",
    "tool_task": "任务执行",
}

_POOL_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("code", "coding", "编程", "代码", "开发", "debug", "部署"), "coding"),
    (("data", "数据", "报表", "分析", "统计", "sql"), "data"),
    (("research", "研究", "检索", "搜索", "调研", "新闻"), "research"),
    (("office", "文档", "报告", "周报", "ppt", "word", "excel", "表格"), "office"),
    (("客服", "customer", "工单", "售后"), "customer_service"),
)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass
class RepeatedTaskCluster:
    signature: str
    category: str
    count: int
    resolved: int
    failed: int
    tool_calls: int
    samples: list[str] = field(default_factory=list)

    @property
    def failure_rate(self) -> float:
        return (self.failed / self.count) if self.count else 0.0


@inject
@dataclass
class AgentEvolutionService(BaseService):
    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 检测：重复确定性任务
    # ------------------------------------------------------------------

    def mine_repeated_tasks(
        self,
        account_id,
        *,
        days: int = DEFAULT_DAYS,
        min_count: int = DEFAULT_MIN_COUNT,
    ) -> list[RepeatedTaskCluster]:
        cutoff = _now() - timedelta(days=max(int(days), 1))
        resolved = func.sum(case((TaskEpisode.outcome == "resolved", 1), else_=0))
        failed = func.sum(
            case(
                (TaskEpisode.outcome.in_(("failed", "unresolved")), 1),
                else_=0,
            )
        )
        rows = (
            self.db.session.query(
                TaskEpisode.task_signature,
                func.max(TaskEpisode.task_category),
                func.count(),
                resolved,
                failed,
                func.sum(TaskEpisode.tool_calls),
            )
            .filter(
                TaskEpisode.account_id == account_id,
                TaskEpisode.created_at >= cutoff,
                TaskEpisode.task_signature != "",
            )
            .group_by(TaskEpisode.task_signature)
            .having(func.count() >= max(int(min_count), 1))
            .order_by(func.count().desc())
            .limit(MAX_CLUSTERS_PER_RUN * 2)
            .all()
        )
        clusters: list[RepeatedTaskCluster] = []
        for signature, category, count, resolved_count, failed_count, tool_calls in rows:
            text = str(signature or "").strip()
            if not self._is_meaningful(text):
                continue
            category_text = str(category or "").strip()
            tool_total = int(tool_calls or 0)
            # 纯闲聊既无分类也无工具调用，不作为垂直能力候选
            if not category_text and tool_total == 0 and len(text) < 12:
                continue
            clusters.append(
                RepeatedTaskCluster(
                    signature=text,
                    category=category_text,
                    count=int(count or 0),
                    resolved=int(resolved_count or 0),
                    failed=int(failed_count or 0),
                    tool_calls=tool_total,
                )
            )
        self._attach_samples(clusters)
        return clusters

    @staticmethod
    def _is_meaningful(signature: str) -> bool:
        text = signature.strip().lower()
        if len(text) < 4 or text in _TRIVIAL_SIGNATURES:
            return False
        return True

    def _attach_samples(self, clusters: list[RepeatedTaskCluster]) -> None:
        if not clusters:
            return
        signatures = [item.signature for item in clusters]
        try:
            rows = (
                self.db.session.query(
                    TaskEpisode.task_signature, TaskEpisode.query_excerpt
                )
                .filter(TaskEpisode.task_signature.in_(signatures))
                .order_by(TaskEpisode.created_at.desc())
                .limit(600)
                .all()
            )
        except Exception:
            logger.warning("加载任务样本失败（不影响聚类）", exc_info=True)
            return
        bucket: dict[str, list[str]] = {}
        for signature, excerpt in rows:
            text = str(excerpt or "").strip()
            if not text:
                continue
            items = bucket.setdefault(str(signature), [])
            if len(items) < 3 and text not in items:
                items.append(text[:500])
        for cluster in clusters:
            cluster.samples = bucket.get(cluster.signature, [])

    # ------------------------------------------------------------------
    # 草稿生成
    # ------------------------------------------------------------------

    def _tool_catalog(self) -> list[dict[str, Any]]:
        try:
            from internal.model.builtin_tool import BuiltinTool, BuiltinToolProvider

            rows = (
                self.db.session.query(BuiltinTool, BuiltinToolProvider.name)
                .join(BuiltinToolProvider, BuiltinTool.provider_id == BuiltinToolProvider.id)
                .filter(BuiltinTool.enabled.is_(True))
                .limit(TOOL_CATALOG_LIMIT)
                .all()
            )
        except Exception:
            logger.warning("加载内置工具目录失败", exc_info=True)
            return []
        catalog: list[dict[str, Any]] = []
        for tool, provider_name in rows:
            keywords = tool.task_keywords if isinstance(tool.task_keywords, list) else []
            catalog.append(
                {
                    "id": f"{provider_name}:{tool.name}",
                    "provider": str(provider_name or ""),
                    "name": str(tool.name or ""),
                    "label": str(tool.label or ""),
                    "description": str(tool.description or "")[:160],
                    "keywords": [str(item) for item in keywords][:8],
                }
            )
        return catalog

    def _platform_knowledge_bases(self) -> list[dict[str, str]]:
        try:
            rows = (
                self.db.session.query(KnowledgeBase)
                .filter(
                    KnowledgeBase.knowledge_scope == "system",
                    KnowledgeBase.owner_account_id.is_(None),
                )
                .limit(20)
                .all()
            )
        except Exception:
            return []
        return [
            {
                "id": str(row.id),
                "name": str(row.name or ""),
                "description": str(row.description or "")[:120],
            }
            for row in rows
        ]

    def _default_model_config(self, tier: str) -> dict[str, Any]:
        try:
            row = (
                self.db.session.query(ResourcePoolConfig)
                .filter(
                    ResourcePoolConfig.status == "active",
                    ResourcePoolConfig.model_type == "chat",
                    ResourcePoolConfig.tier == tier,
                )
                .order_by(
                    ResourcePoolConfig.priority.desc(), ResourcePoolConfig.created_at.asc()
                )
                .first()
            )
            if row is None:
                return {}
            return {"provider": row.provider, "model": row.model_name, "parameters": {}}
        except Exception:
            return {}

    def build_draft(
        self, cluster: RepeatedTaskCluster, *, account_id=None
    ) -> Optional[dict[str, Any]]:
        """生成完整草稿；拼不齐时返回 None（不建空壳）。

        若该任务签名已有 ACTIVE 的涌现技能，把技能模板作为“已验证流程”证据
        注入草稿（Skill → App 闭环），并把 skill_id 记入 agent_metadata 供后续
        使用回传；不直接把 Neo4j Skill 塞进 App.skills（那是 SkillPackage 域）。
        """
        catalog = self._tool_catalog()
        knowledge_bases = self._platform_knowledge_bases()
        skill_evidence = self._skill_evidence(account_id, cluster.signature)
        draft = self._llm_draft(
            cluster,
            catalog,
            knowledge_bases,
            account_id=account_id,
            skill_evidence=skill_evidence,
        )
        if draft is None:
            draft = self._fallback_draft(
                cluster, catalog, skill_evidence=skill_evidence
            )
            if draft is not None:
                draft["_draft_source"] = "fallback"
        else:
            draft["_draft_source"] = "llm"
        if draft is None:
            return None
        # Skill → App 确定性收口：LLM 草稿不保证把技能模板写进提示词（实测丢失），
        # 这里补齐「已验证流程」段；兜底草稿已拼过则不重复。
        template = str((skill_evidence or {}).get("template") or "").strip()
        if template and template[:40] not in str(draft.get("preset_prompt") or ""):
            draft["preset_prompt"] = (
                str(draft.get("preset_prompt") or "").rstrip()
                + "\n\n已验证流程（来自用户重复任务，参数不明确时先向用户确认）：\n"
                + template[:1500]
            )
        return draft

    def _skill_evidence(
        self, account_id, signature: str
    ) -> Optional[dict[str, Any]]:
        """按任务签名取该用户已验证（ACTIVE）的涌现技能。"""
        if not account_id or not signature:
            return None
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.skill_emergence import SkillEmergence

            owner_key = MemoryOwnerKey.for_user(account_id).to_key()
            emergence = SkillEmergence()
            skill = emergence.find_active_skill_by_signature(owner_key, signature)
            if skill is None:
                return None
            stats = emergence.cross_owner_stats(skill.source_signature or signature)
            return {
                "skill_id": skill.skill_id,
                "name": skill.name,
                "description": skill.description,
                "template": skill.template,
                "source_signature": skill.source_signature,
                "use_count": int(skill.use_count or 0),
                # 审批页隐私参考：同签名技能来自多少账号（不自动公开）
                "source_owners": int(stats.get("owners") or 0),
                "cross_owner_use_count": int(stats.get("use_count") or 0),
            }
        except Exception:
            logger.warning("读取技能证据失败（跳过 Skill→App 增强）", exc_info=True)
            return None

    def _llm_draft(
        self,
        cluster: RepeatedTaskCluster,
        catalog: list[dict[str, Any]],
        knowledge_bases: list[dict[str, str]],
        *,
        account_id=None,
        skill_evidence: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        if not self._consume_llm_budget(account_id):
            return None
        try:
            from internal.service.language_model_service import LanguageModelService
            from internal.service.prompt_sync_service import PromptSyncService

            model = LanguageModelService.get_feature_model(FEATURE_KEY)
            # agent 类 prompt 的权威在 prompt_template（PromptSyncService），
            # 不是 system_prompts.yaml 的 SystemPromptLibraryService —— 用错服务
            # 会拿到空串，导致永远走确定性兜底、进化补丁恒为空。
            prompt = PromptSyncService.get_prompt(
                PROMPT_KEY,
                signature=cluster.signature[:400],
                category=cluster.category or "未分类",
                samples=json.dumps(cluster.samples, ensure_ascii=False),
                stats=json.dumps(
                    {
                        "count": cluster.count,
                        "resolved": cluster.resolved,
                        "failed": cluster.failed,
                        "tool_calls": cluster.tool_calls,
                    },
                    ensure_ascii=False,
                ),
                tool_catalog=json.dumps(catalog, ensure_ascii=False),
                knowledge_bases=json.dumps(knowledge_bases, ensure_ascii=False),
                skill_evidence=json.dumps(
                    skill_evidence or {}, ensure_ascii=False, default=str
                ),
            )
            if not prompt:
                logger.warning("垂直 Agent 草稿 prompt 不存在 key=%s", PROMPT_KEY)
                return None
            response = model.invoke(prompt)
            raw = getattr(response, "content", response)
            if isinstance(raw, list):
                raw = "\n".join(
                    str(part.get("text", "") if isinstance(part, dict) else part)
                    for part in raw
                )
            data = self._parse_json(str(raw or ""))
            if not data:
                return None
            return self._validate_draft(
                data,
                cluster,
                catalog,
                knowledge_bases,
                skill_evidence=skill_evidence,
            )
        except Exception:
            logger.info("垂直 Agent 草稿 LLM 不可用，使用确定性兜底", exc_info=True)
            return None

    @staticmethod
    def _consume_llm_budget(account_id) -> bool:
        """每日草稿生成 LLM 预算（按账号）；Redis 不可用时不阻塞。"""
        if not account_id:
            return True
        try:
            from datetime import date

            from internal.extension.redis_extension import redis_client

            key = f"agent_evolution:draft:{account_id}:{date.today().isoformat()}"
            count = int(redis_client.incr(key))
            if count == 1:
                redis_client.expire(key, 2 * 86400)
            return count <= MAX_LLM_DRAFTS_PER_DAY
        except Exception:
            return True

    @staticmethod
    def _parse_json(raw: str) -> Optional[dict[str, Any]]:
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except (ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    def _validate_draft(
        self,
        data: dict[str, Any],
        cluster: RepeatedTaskCluster,
        catalog: list[dict[str, Any]],
        knowledge_bases: list[dict[str, str]],
        *,
        skill_evidence: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        name = self._clean_name(str(data.get("name") or ""), cluster)
        prompt = str(data.get("preset_prompt") or "").strip()
        if not name or len(prompt) < 20:
            return None
        description = str(data.get("description") or cluster.signature)[:500]

        by_id = {item["id"]: item for item in catalog}
        heuristic = self._heuristic_tools(cluster, catalog)
        heuristic_ids = {item["id"] for item in heuristic}
        tool_ids = [
            str(item).strip()
            for item in (data.get("tools") or [])
            if str(item).strip()
        ]
        llm_tools = [by_id[item] for item in tool_ids if item in by_id]
        if heuristic_ids:
            # 有关键词命中时，只保留命中的工具（防止模型顺手选到不相关能力）
            tools = [item for item in llm_tools if item["id"] in heuristic_ids] or heuristic
        else:
            tools = llm_tools
        tools = tools[:MAX_TOOL_CANDIDATES]

        kb_ids = {item["id"] for item in knowledge_bases}
        selected_kbs = [
            str(item)
            for item in (data.get("knowledge_base_ids") or [])
            if str(item) in kb_ids
        ]

        capabilities = [item[:24] for item in (self._string_list(data.get("capabilities")) or [cluster.category or name])]
        task_types = self._string_list(data.get("task_types")) or [
            cluster.category or "general"
        ]
        pool = str(data.get("primary_pool") or "").strip() or self._pool_for(cluster)
        tier = str(data.get("model_tier") or "2").strip()
        if tier not in {"1", "2", "3"}:
            tier = "2"

        return {
            "name": name,
            "description": description,
            "preset_prompt": prompt,
            "tools": self._to_tools_config(tools),
            "knowledge_base_ids": selected_kbs,
            "model_config": self._default_model_config(tier),
            "workflows": [],
            "agent_metadata": normalize_agent_metadata(
                {
                    "capabilities": list(dict.fromkeys([*capabilities, cluster.category]))[:8],
                    "task_types": list(dict.fromkeys([*task_types, cluster.category]))[:8],
                    "primary_pool": pool,
                    "model_tier": tier,
                    "routing_priority": 60,
                    "evolution_managed": True,
                    "enabled": True,
                    "source_skill_ids": (
                        [skill_evidence["skill_id"]] if skill_evidence else []
                    ),
                }
            ),
            "skill_refs": [skill_evidence] if skill_evidence else [],
        }

    def _fallback_draft(
        self,
        cluster: RepeatedTaskCluster,
        catalog: list[dict[str, Any]],
        *,
        skill_evidence: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        name = self._clean_name("", cluster)
        tools = self._heuristic_tools(cluster, catalog)
        preset_prompt = (
            f"你是「{name}」，负责处理用户在固定领域内反复委托的这类任务。\n"
            "工作方式：\n"
            "1. 先确认输入信息是否完整，缺失时明确说明需要什么；\n"
            "2. 优先使用可用工具获取真实数据，禁止编造事实或数字；\n"
            "3. 按固定结构输出结果，便于用户直接使用；\n"
            "4. 完成后简要说明做了什么、结果在哪里。"
        )
        if skill_evidence and str(skill_evidence.get("template") or "").strip():
            preset_prompt += (
                "\n\n已验证流程（来自用户重复任务，参数不明确时先向用户确认）：\n"
                + str(skill_evidence["template"]).strip()[:1500]
            )
        pool = self._pool_for(cluster)
        return {
            "name": name or "自动化任务助手",
            "description": "由重复任务自动沉淀的垂直能力助手",
            "preset_prompt": preset_prompt,
            "tools": self._to_tools_config(tools),
            "knowledge_base_ids": [],
            "model_config": self._default_model_config("2"),
            "workflows": [],
            "agent_metadata": normalize_agent_metadata(
                {
                    "capabilities": [(cluster.category or "自动沉淀")[:12]],
                    "task_types": [cluster.category or "general"],
                    "primary_pool": pool,
                    "model_tier": "2",
                    "routing_priority": 60,
                    "evolution_managed": True,
                    "enabled": True,
                    "source_skill_ids": (
                        [skill_evidence["skill_id"]] if skill_evidence else []
                    ),
                }
            ),
            "skill_refs": [skill_evidence] if skill_evidence else [],
        }

    def _clean_name(self, name: str, cluster: RepeatedTaskCluster) -> str:
        raw = str(name or "").strip()
        generic = {
            "",
            "data",
            "general",
            "tool_task",
            "agent",
            "assistant",
            cluster.category.lower() if cluster.category else "",
        }
        if raw and raw.lower() not in generic and len(raw) >= 2:
            return raw[:40]
        label = _CATEGORY_LABELS.get(cluster.category or "")
        if label:
            return f"{label}助手"
        return "自动化任务助手"

    @staticmethod
    def _string_list(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()][:8]

    def _heuristic_tools(
        self, cluster: RepeatedTaskCluster, catalog: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        signature_text = cluster.signature.lower()
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in catalog:
            haystack = " ".join(
                [
                    item.get("name", ""),
                    item.get("label", ""),
                    item.get("description", ""),
                    " ".join(item.get("keywords") or []),
                ]
            ).lower()
            score = 0
            for keyword in item.get("keywords") or []:
                keyword_text = str(keyword).strip().lower()
                if keyword_text and keyword_text in signature_text:
                    score += 2
            # 英文词只作为弱信号，且排除 data/file/tool 这类泛词
            for token in re.findall(r"[a-zA-Z_]{4,}", signature_text):
                if token in {"data", "file", "files", "tool", "tools", "text", "agent"}:
                    continue
                if token in haystack:
                    score += 1
            if score >= 2:
                scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:MAX_TOOL_CANDIDATES]]

    @staticmethod
    def _to_tools_config(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "type": "builtin_tool",
                "provider_id": item["provider"],
                "tool_id": item["name"],
                "params": {},
            }
            for item in tools
        ]

    def _pool_for(self, cluster: RepeatedTaskCluster) -> str:
        text = f"{cluster.signature} {cluster.category}".lower()
        for keywords, pool in _POOL_KEYWORDS:
            if any(keyword in text for keyword in keywords):
                return pool
        return "general"

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------

    def _get_state(self, signature: str) -> Optional[AgentEvolutionState]:
        return (
            self.db.session.query(AgentEvolutionState)
            .filter(AgentEvolutionState.source_signature == signature)
            .first()
        )

    def _upsert_state(self, cluster: RepeatedTaskCluster, **updates) -> AgentEvolutionState:
        state = self._get_state(cluster.signature)
        payload = {
            "cluster_category": cluster.category[:64],
            "last_sample_count": cluster.count,
            **updates,
        }
        if state is None:
            return self.create(
                AgentEvolutionState,
                source_signature=cluster.signature[:255],
                **payload,
            )
        self.update(state, updated_at=_now(), **payload)
        return state

    def _sync_states(self) -> None:
        try:
            states = (
                self.db.session.query(AgentEvolutionState)
                .filter(
                    AgentEvolutionState.app_id.is_(None),
                    AgentEvolutionState.last_proposal_id.isnot(None),
                )
                .all()
            )
            if not states:
                return
            from internal.model.agent_creation_proposal import AgentCreationProposal

            proposal_ids = [row.last_proposal_id for row in states]
            proposals = (
                self.db.session.query(AgentCreationProposal)
                .filter(AgentCreationProposal.id.in_(proposal_ids))
                .all()
            )
            by_id = {row.id: row for row in proposals}
            for state in states:
                proposal = by_id.get(state.last_proposal_id)
                if proposal is None:
                    continue
                if getattr(proposal, "created_app_id", None):
                    self.update(
                        state,
                        app_id=proposal.created_app_id,
                        last_error="",
                        updated_at=_now(),
                    )
                elif str(proposal.status) in ("rejected", "failed"):
                    self.update(
                        state,
                        last_proposal_id=None,
                        last_error=f"提案{proposal.status}",
                        updated_at=_now(),
                    )
        except Exception:
            logger.warning("同步进化状态失败（不影响本轮）", exc_info=True)

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------

    def run_for_account(
        self,
        account_id,
        *,
        days: int = DEFAULT_DAYS,
        min_count: int = DEFAULT_MIN_COUNT,
    ) -> dict[str, int]:
        self._sync_states()
        retired = self._retire_stale_agents(account_id)
        clusters = self.mine_repeated_tasks(
            account_id, days=days, min_count=min_count
        )
        proposals = evolved = skipped = 0
        for cluster in clusters:
            if proposals >= MAX_PROPOSALS_PER_RUN and evolved >= MAX_EVOLUTIONS_PER_RUN:
                break
            state = self._get_state(cluster.signature)
            if state is not None and state.app_id:
                if evolved < MAX_EVOLUTIONS_PER_RUN and self._evolve_existing(
                    state, cluster
                ):
                    evolved += 1
                else:
                    skipped += 1
                continue
            if state is not None and state.last_proposal_id:
                skipped += 1
                continue
            if proposals >= MAX_PROPOSALS_PER_RUN:
                skipped += 1
                continue
            draft = self.build_draft(cluster, account_id=account_id)
            if draft is None:
                self._upsert_state(cluster, last_error="草稿配置无法生成")
                skipped += 1
                continue
            if self._is_duplicate(draft):
                self._upsert_state(cluster, last_error="已存在高度相似的能力，未重复建 App")
                skipped += 1
                continue
            try:
                from internal.service.agent_creation_proposal_service import (
                    AgentCreationProposalService,
                )

                proposal = AgentCreationProposalService(db=self.db).create_proposal(
                    requirement=f"重复任务沉淀：{cluster.signature[:200]}（{cluster.count} 次）",
                    draft_config={k: v for k, v in draft.items() if k != "_draft_source"},
                    account_id=account_id,
                    proposer_agent="conductor",
                )
            except Exception as exc:
                logger.warning("创建垂直 App 提案失败 signature=%s", cluster.signature[:40], exc_info=True)
                self._upsert_state(cluster, last_error=str(exc)[:500])
                skipped += 1
                continue
            self._upsert_state(
                cluster,
                last_proposal_id=getattr(proposal, "id", None),
                last_error="",
            )
            proposals += 1
        return {
            "clusters": len(clusters),
            "proposals": proposals,
            "evolved": evolved,
            "retired": retired,
            "skipped": skipped,
        }

    def _retire_stale_agents(self, account_id) -> int:
        """30 天无任务片段引用的自进化 App → 自动下架（保留记录）。"""
        try:
            from datetime import timedelta

            from app.http.module import injector
            from internal.model import App
            from internal.service.app_service import AppService

            # 分页扫描（每批 200，最多 1000）：单次 limit 200 在账号多时会漏扫，
            # 导致「过期 App 一直不下架」。
            states: list[AgentEvolutionState] = []
            for offset in range(0, 1000, 200):
                batch = (
                    self.db.session.query(AgentEvolutionState)
                    .filter(AgentEvolutionState.app_id.isnot(None))
                    .order_by(AgentEvolutionState.updated_at.asc())
                    .offset(offset)
                    .limit(200)
                    .all()
                )
                if not batch:
                    break
                states.extend(batch)
            if not states:
                return 0
            app_ids = [state.app_id for state in states]
            app_map = {
                row.id: row
                for row in self.db.session.query(App).filter(App.id.in_(app_ids)).all()
            }
            cutoff = _now() - timedelta(days=30)
            retired = 0
            for state in states:
                app = app_map.get(state.app_id)
                if app is None or str(app.status or "") != "published":
                    continue
                meta = getattr(app, "normalized_agent_metadata", None) or {}
                if app.account_id is not None or not meta.get("evolution_managed"):
                    continue
                created_at = getattr(app, "created_at", None)
                if created_at is not None and _now() - created_at < timedelta(days=7):
                    continue
                used = (
                    self.db.session.query(TaskEpisode.id)
                    .filter(
                        TaskEpisode.created_at >= cutoff,
                        (TaskEpisode.app_id == app.id)
                        | (TaskEpisode.agent_ids.contains([str(app.id)])),
                    )
                    .first()
                )
                if used is not None:
                    continue
                try:
                    actor = ""
                    try:
                        from internal.service.assistant_agent_resolver import (
                            resolve_assistant_agent_app_id,
                        )

                        actor = str(resolve_assistant_agent_app_id(self.db))
                    except Exception:
                        actor = ""
                    injector.get(AppService).retire_platform_agent(
                        app.id,
                        reason="30 天无任务片段引用，自动退役",
                        actor_agent_id=actor,
                    )
                    self.update(
                        state,
                        last_error="已自动退役：30 天无调用",
                        updated_at=_now(),
                    )
                    retired += 1
                except Exception:
                    logger.warning("自动退役失败 app=%s", app.id, exc_info=True)
            return retired
        except Exception:
            logger.warning("自动退役扫描失败（不影响本轮）", exc_info=True)
            return 0

    def evolution_overview(self, *, limit: int = 100) -> dict[str, Any]:
        """管理端只读概览：自进化状态 + App 使用/质量指标。"""
        from internal.model import App

        states = (
            self.db.session.query(AgentEvolutionState)
            .order_by(AgentEvolutionState.updated_at.desc())
            .limit(max(int(limit or 100), 1))
            .all()
        )
        if not states:
            return {"items": [], "totals": {"managed": 0, "published": 0}}
        app_ids = [state.app_id for state in states if state.app_id]
        app_map = {}
        if app_ids:
            app_map = {
                row.id: row
                for row in self.db.session.query(App).filter(App.id.in_(app_ids)).all()
            }
        metrics: dict[str, dict[str, int]] = {}
        signatures = [state.source_signature for state in states if state.source_signature]
        if signatures:
            rows = (
                self.db.session.query(
                    TaskEpisode.task_signature,
                    func.count(),
                    func.sum(case((TaskEpisode.outcome == "resolved", 1), else_=0)),
                    func.sum(
                        case(
                            (TaskEpisode.outcome.in_(("failed", "unresolved")), 1),
                            else_=0,
                        )
                    ),
                )
                .filter(TaskEpisode.task_signature.in_(signatures))
                .group_by(TaskEpisode.task_signature)
                .all()
            )
            metrics = {
                str(row[0]): {
                    "episodes": int(row[1] or 0),
                    "resolved": int(row[2] or 0),
                    "failed": int(row[3] or 0),
                }
                for row in rows
            }
        items = []
        for state in states:
            app = app_map.get(state.app_id) if state.app_id else None
            stat = metrics.get(state.source_signature, {})
            used_episodes = 0
            if state.app_id:
                try:
                    used_episodes = int(
                        self.db.session.query(func.count(TaskEpisode.id))
                        .filter(
                            TaskEpisode.agent_ids.contains([str(state.app_id)])
                        )
                        .scalar()
                        or 0
                    )
                except Exception:
                    used_episodes = 0
            meta = getattr(app, "normalized_agent_metadata", None) or {} if app else {}
            items.append(
                {
                    "signature": state.source_signature,
                    "category": state.cluster_category,
                    "app_id": str(state.app_id) if state.app_id else "",
                    "app_name": getattr(app, "name", "") if app else "",
                    "status": getattr(app, "status", "") if app else "",
                    "managed": bool(meta.get("evolution_managed")) if app else False,
                    "sample_count": int(state.last_sample_count or 0),
                    "evolution_count": int(state.evolution_count or 0),
                    "last_evolved_at": state.last_evolved_at.isoformat()
                    if state.last_evolved_at
                    else None,
                    "last_error": state.last_error,
                    "episodes": stat.get("episodes", 0),
                    "used_episodes": used_episodes,
                    "resolved": stat.get("resolved", 0),
                    "failed": stat.get("failed", 0),
                }
            )
        return {
            "items": items,
            "totals": {
                "managed": len(items),
                "published": sum(1 for item in items if item["status"] == "published"),
            },
        }

    def _is_duplicate(self, draft: dict[str, Any]) -> bool:
        try:
            from internal.service.agent_creation_proposal_service import (
                AgentCreationProposalService,
                build_capability_fingerprint,
            )

            similar = AgentCreationProposalService(db=self.db).find_similar_agents(
                build_capability_fingerprint(draft)
            )
            return bool(
                similar
                and float(similar[0].get("similarity") or 0) >= DUPLICATE_THRESHOLD
            )
        except Exception:
            return False

    def _evolve_existing(
        self, state: AgentEvolutionState, cluster: RepeatedTaskCluster
    ) -> bool:
        try:
            from app.http.module import injector
            from internal.model import App
            from internal.service.app_service import AppService

            app = (
                self.db.session.query(App)
                .filter(App.id == state.app_id)
                .first()
            )
            if app is None or str(app.status or "") != "published":
                self.update(state, last_error="目标 App 不存在或未发布", updated_at=_now())
                return False
            meta = getattr(app, "normalized_agent_metadata", None) or {}
            if app.account_id is not None or not meta.get("evolution_managed"):
                self.update(
                    state,
                    last_error="目标 App 不是自进化管理的平台 App，跳过",
                    updated_at=_now(),
                )
                return False
            if state.last_evolved_at is not None:
                if _now() - state.last_evolved_at < EVOLVE_COOLDOWN:
                    return False
                if cluster.count < int(state.last_sample_count or 0) + EVOLVE_MIN_NEW_SAMPLES:
                    return False
            draft = self.build_draft(cluster)
            if draft is None:
                self.update(state, last_error="进化草稿生成失败", updated_at=_now())
                return False
            # 兜底模板只用于“首次建 App”；已有 App 不能被降级模板覆盖，
            # 否则一次 LLM 草稿失败会把专业 prompt 换回通用模板。
            if draft.get("_draft_source") != "llm":
                self.update(
                    state,
                    last_sample_count=cluster.count,
                    last_error="进化草稿降级为兜底模板，跳过覆盖",
                    updated_at=_now(),
                )
                return False
            patch = self._build_patch(app, draft)
            if not patch:
                self.update(
                    state,
                    last_sample_count=cluster.count,
                    last_error="",
                    updated_at=_now(),
                )
                return False
            # 审计的 agent_id 是 UUID 列：用「小钰」身份锚点应用 id，而不是字符串 "conductor"
            try:
                from internal.service.assistant_agent_resolver import (
                    resolve_assistant_agent_app_id,
                )

                actor_agent_id = str(resolve_assistant_agent_app_id(self.db))
            except Exception:
                actor_agent_id = ""
            result = injector.get(AppService).evolve_platform_agent(
                app.id,
                patch=patch,
                quality_gate=True,
                actor_agent_id=actor_agent_id,
            )
            published = bool(result.get("published"))
            self.update(
                state,
                last_sample_count=cluster.count,
                evolution_count=int(state.evolution_count or 0) + 1,
                last_evolved_at=_now(),
                last_error="" if published else f"质量门禁拦截：{result.get('reason') or ''}",
                updated_at=_now(),
            )
            return published
        except Exception as exc:
            logger.warning("垂直 App 进化失败 app=%s", state.app_id, exc_info=True)
            self.update(state, last_error=str(exc)[:500], updated_at=_now())
            return False

    def _build_patch(
        self, app, draft: dict[str, Any], *, config_service=None
    ) -> dict[str, Any]:
        # 必须走 injector：AppService/AppConfigService 都依赖多个 provider manager，
        # 直接 new 会缺构造参数（真机回归发现）。
        if config_service is None:
            from app.http.module import injector
            from internal.service.app_service import AppService

            config_service = injector.get(AppService).app_config_service
        current = config_service.get_draft_app_config(app, persist_changes=False)
        patch: dict[str, Any] = {}

        prompt = str(draft.get("preset_prompt") or "").strip()
        if prompt and prompt != str(current.get("preset_prompt") or "").strip():
            patch["preset_prompt"] = prompt

        if self._canonical_tools(draft.get("tools")) != self._canonical_tools(
            current.get("tools")
        ):
            patch["tools"] = draft.get("tools") or []

        if sorted(draft.get("knowledge_base_ids") or []) != sorted(
            current.get("knowledge_base_ids") or []
        ):
            patch["knowledge_base_ids"] = draft.get("knowledge_base_ids") or []

        model_config = draft.get("model_config") or {}
        if model_config and model_config != (current.get("model_config") or {}):
            patch["model_config"] = model_config

        draft_meta = draft.get("agent_metadata") or {}
        current_meta = getattr(app, "normalized_agent_metadata", None) or {}
        meta_patch = {
            key: draft_meta[key]
            for key in ("capabilities", "task_types", "primary_pool", "model_tier")
            if draft_meta.get(key) != current_meta.get(key)
        }
        if meta_patch:
            patch["agent_metadata"] = meta_patch
        return patch

    @staticmethod
    def _canonical_tools(tools: Any) -> list[str]:
        result: list[str] = []
        for item in tools or []:
            if not isinstance(item, dict):
                continue
            # 兼容两种形态：存储态（provider_id/tool_id）与运行时富化态（provider.id/tool.name）
            provider_block = item.get("provider") if isinstance(item.get("provider"), dict) else {}
            tool_block = item.get("tool") if isinstance(item.get("tool"), dict) else {}
            provider = str(item.get("provider_id") or provider_block.get("id") or "").strip()
            tool = str(item.get("tool_id") or tool_block.get("name") or "").strip()
            if provider and tool:
                result.append(f"{provider}:{tool}")
        return sorted(result)
