"""主页会话路由：判断主页一条新消息应「新建会话」还是「续接旧会话」。

精度优先（用户明确要求）：宁可反问，也不静默跳错会话。判定分三段：

1. 无指代信号 → 直接新建（不查库、不调模型，零额外延迟）；
2. 有指代信号 → 词面检索最近会话，取候选；
3. 有候选 → 轻量模型精判（`{resume|new|clarify, conversation_id, confidence}`）；
   模型未配置/超时/低置信 → `clarify`（前端展示候选卡让用户点选）。

本模块的纯函数（指代检测、候选打分、决策矩阵）可独立单测；DB 查询与模型
调用在 `HomeSessionRouter` 服务里，便于替换与降级。
"""
from __future__ import annotations

import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from injector import inject
from sqlalchemy import desc

from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from internal.lib.helper import naive_utc_epoch

logger = logging.getLogger(__name__)

# 精判专用有界执行器：槽位占满时不排队、直接降级反问，避免模型故障转移
# 留下的长尾线程无限堆积（见 `_invoke_with_timeout`）。
_JUDGE_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="home-route-judge")
_JUDGE_SLOTS = threading.BoundedSemaphore(2)

# 指代信号：出现这些词，才值得付出「检索 + 精判」的延迟。
REFERENCE_MARKERS = (
    "之前",
    "上次",
    "刚才",
    "刚刚",
    "继续",
    "接着",
    "那个",
    "那些",
    # 「那+量词」省略指代：「春天那篇短文呢」「那个文档」都是同一类省略表达。
    "那篇",
    "那首",
    "那段",
    "那份",
    "那次",
    "那张",
    "那条",
    "那件",
    "还没",
    "怎么样了",
    "做完没",
    "做完没有",
    "搞好没",
    "搞完没",
    "前面说",
    "上回",
    # 省略指代词的完成态疑问（「视频导出完了吗」）：语义上仍在问进行中的旧任务，
    # 无候选时仍走 new，不会误跳。
    "完了吗",
    "完了没",
    "好了吗",
    "好了没",
    "弄好了",
    "做完了",
    "完成了吗",
    "完成没",
    "进度",
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_WORD_RE = re.compile(r"[A-Za-z0-9_]{2,}")

# 中文虚词/指代/疑问字与词组。不过滤时几乎每个会话都会命中（实测：「春天那篇
# 短文呢」的 top1 会是 recent_text 最长的那条会话），候选排序被噪声主导。
_STOP_SINGLES = frozenset(
    "的了是在有和与就都也还很太最更没不我你他她它这那哪个些么呢吗吧啊呀哦嗯"
    "把被给让对从到向于为以而且但或如所因然又将已请帮看下点儿要会能可需"
    "什怎怎样如何谁哪"
)
_STOP_BIGRAMS = frozenset(
    {
        "那个",
        "那些",
        "这个",
        "这些",
        "哪个",
        "哪些",
        "什么",
        "怎么",
        "怎样",
        "如何",
        "一下",
        "之前",
        "上次",
        "刚才",
        "刚刚",
        "继续",
        "接着",
        "好了",
        "完了",
        "的吗",
        "了没",
        "了吗",
        "做完",
        "弄好",
        "请问",
        "帮我",
        "看看",
        "可以",
        "一个",
        "现在",
        "今天",
        "昨天",
        "明天",
        "时候",
    }
)


@dataclass(frozen=True)
class RouteDecision:
    """主页路由结果。`candidates` 直接供前端反问卡渲染。"""

    decision: str  # new / resume / clarify
    conversation_id: str | None = None
    confidence: float = 0.0
    candidates: list[dict] = field(default_factory=list)
    reason: str = ""


def has_reference_marker(query: str) -> bool:
    """是否出现「指代旧会话」的信号词。"""
    text = str(query or "")
    return any(marker in text for marker in REFERENCE_MARKERS)


def _terms(text: str) -> tuple[set[str], set[str], set[str]]:
    raw = str(text or "")
    chars = _CJK_RE.findall(raw)
    singles = {char for char in chars if char not in _STOP_SINGLES}
    words = {word.lower() for word in _WORD_RE.findall(raw)}
    bigrams = {
        chars[index] + chars[index + 1]
        for index in range(len(chars) - 1)
        if chars[index] not in _STOP_SINGLES
        and chars[index + 1] not in _STOP_SINGLES
        and chars[index] + chars[index + 1] not in _STOP_BIGRAMS
    }
    return singles, words, bigrams


def score_candidate(
    query: str,
    *,
    title: str = "",
    recent_text: str = "",
    summary: str = "",
) -> float:
    """候选会话打分：标题权重最高（用户口头指代通常命中标题）。

    与上下文分段召回同一口径（中文 2-gram/单字 + 英文词），不引入向量与 LLM，
    保证阶段 1 的低延迟。
    """
    q_single, q_words, q_bigrams = _terms(query)
    if not q_single and not q_words:
        return 0.0

    t_single, t_words, t_bigrams = _terms(title)
    r_single, r_words, r_bigrams = _terms(recent_text)
    s_single, s_words, s_bigrams = _terms(summary)

    title_score = (
        2.0 * len(q_bigrams & t_bigrams)
        + 0.6 * len(q_single & t_single)
        + 1.5 * len(q_words & t_words)
    )
    recent_score = (
        2.0 * len(q_bigrams & r_bigrams)
        + 0.6 * len(q_single & r_single)
        + 1.5 * len(q_words & r_words)
    )
    summary_score = (
        2.0 * len(q_bigrams & s_bigrams)
        + 0.6 * len(q_single & s_single)
        + 1.5 * len(q_words & s_words)
    )
    return title_score * 2.0 + recent_score * 0.8 + summary_score * 0.6


def build_candidates(
    query: str,
    sessions: list[dict],
    *,
    limit: int = 3,
) -> list[dict]:
    """给候选会话打分并取 top-N（同分按更新更近优先）。

    `sessions` 每项需含 conversation_id/title/recent_text/summary/updated_at。
    """
    scored: list[dict] = []
    for session in sessions or []:
        score = score_candidate(
            query,
            title=str(session.get("title") or ""),
            recent_text=str(session.get("recent_text") or ""),
            summary=str(session.get("summary") or ""),
        )
        if score <= 0:
            continue
        scored.append({**session, "score": round(score, 3)})
    scored.sort(
        key=lambda item: (
            -float(item.get("score") or 0),
            -(float(item.get("updated_at") or 0)),
        )
    )
    return scored[: max(int(limit), 0)]


def decide_route(
    *,
    has_marker: bool,
    candidates: list[dict],
    llm_verdict: dict | None = None,
    confidence_threshold: float = 0.85,
) -> RouteDecision:
    """决策矩阵（精度优先）：只有高置信且目标在候选内才 resume。

    - 无指代 → new（零延迟路径）；
    - 有指代但无候选 → new（没找到，不硬跳）；
    - 有指代 + 候选：模型高置信 resume 且目标合法 → resume；
      模型判 new 且高置信 → new；其余（低置信/超时/未配置/目标不在候选）→ clarify。
    """
    if not has_marker:
        return RouteDecision(decision="new", reason="no_reference")
    if not candidates:
        return RouteDecision(decision="new", reason="no_candidate")

    verdict = llm_verdict or {}
    decision = str(verdict.get("decision") or "").strip().lower()
    try:
        confidence = float(verdict.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    threshold = float(confidence_threshold or 0)

    if decision == "resume" and confidence >= threshold:
        target = str(verdict.get("conversation_id") or "")
        valid_ids = {str(item.get("conversation_id") or "") for item in candidates}
        if target and target in valid_ids:
            return RouteDecision(
                decision="resume",
                conversation_id=target,
                confidence=confidence,
                candidates=candidates,
                reason="llm_resume",
            )
        # 模型编造了候选之外的 id：不跳，交给用户点选。
        return RouteDecision(
            decision="clarify",
            confidence=confidence,
            candidates=candidates,
            reason="target_not_in_candidates",
        )

    if decision == "new" and confidence >= threshold:
        return RouteDecision(
            decision="new", confidence=confidence, reason="llm_new"
        )

    return RouteDecision(
        decision="clarify",
        confidence=confidence,
        candidates=candidates,
        reason="low_confidence_or_unavailable",
    )

def build_judge_prompt(query: str, candidates: list[dict]) -> str:
    """精判提示词：只输出 JSON；conversation_id 必须是候选之一。"""
    lines = [
        "你是会话路由判定器。用户在主页发了一条消息，判断它是否在指代下面的历史会话。",
        '只输出 JSON：{"decision":"resume|new|clarify","conversation_id":"...","confidence":0.0}',
        "规则：目标是接着旧话题且候选明确 → resume（填该候选 id）；是新话题 → new；",
        "不确定、多个候选都可能、或只是泛泛而谈 → clarify。conversation_id 必须是候选之一。",
        "",
        f"用户消息：{query}",
        "候选会话：",
    ]
    for index, item in enumerate(candidates, 1):
        summary = str(item.get("summary") or item.get("recent_text") or "")[:120]
        lines.append(
            f"{index}. id={item.get('conversation_id')} 标题={item.get('title') or ''} 摘要={summary}"
        )
    return "\n".join(lines)


def parse_judge_verdict(raw: str) -> dict | None:
    """解析模型输出（容忍 ```json 代码块与前后噪声）；失败返回 None。"""
    text = str(raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@inject
@dataclass
class HomeSessionRouter(BaseService):
    """主页路由服务：指代时检索候选 + 模型精判；只读，不创建会话。"""

    db: SQLAlchemy

    def resolve(self, account, query: str) -> RouteDecision:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )
        from internal.service.model_failover_context import model_failover_scope

        with model_failover_scope(
            account_id=getattr(account, "id", None),
            invoke_from="assistant_agent",
            entrypoint="home_route",
            trigger_kind="user_turn",
        ):
            return self._resolve_impl(account, query)

    def _resolve_impl(self, account, query: str) -> RouteDecision:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        text = str(query or "").strip()
        if not text:
            return RouteDecision(decision="new", reason="empty_query")
        cfg = GlobalControlConfigService.get_home_routing()
        if not bool(cfg.get("enabled", True)):
            return RouteDecision(decision="new", reason="disabled")
        # 零延迟路径：没有指代词就不查库、不调模型。
        if not has_reference_marker(text):
            return RouteDecision(decision="new", reason="no_reference")

        candidates = build_candidates(
            text,
            self._load_recent_sessions(account, limit=30),
            limit=int(cfg.get("max_candidates") or 3),
        )
        if not candidates:
            return RouteDecision(decision="new", reason="no_candidate")

        verdict = self._llm_judge(text, candidates, cfg)
        return decide_route(
            has_marker=True,
            candidates=candidates,
            llm_verdict=verdict,
            confidence_threshold=float(cfg.get("confidence_threshold") or 0.85),
        )

    def _load_recent_sessions(self, account, *, limit: int = 30) -> list[dict]:
        """候选会话（标题 + 最近两条消息 + 最新段摘要）。

        根会话与嵌套子会话（对话内任务）都纳入召回：子会话标题常是用户唯一
        记得的主题（「春天那篇短文」），而父会话 `updated_at` 不随子会话变化，
        只取根会话会让整棵子树召不回（真实数据实测）。
        """
        from sqlalchemy import func, select

        from internal.entity.conversation_entity import InvokeFrom, MessageStatus
        from internal.model import Conversation, ConversationSegment, Message

        size = max(int(limit), 1)
        valid_message = (
            self.db.session.query(Message.conversation_id)
            .filter(
                Message.conversation_id == Conversation.id,
                Message.status.in_(
                    [MessageStatus.STOP.value, MessageStatus.NORMAL.value]
                ),
                Message.answer != "",
                ~Message.is_deleted,
            )
            .exists()
        )

        def _query(parent_is_root: bool):
            return (
                self.db.session.query(Conversation)
                .filter(
                    Conversation.created_by == account.id,
                    Conversation.invoke_from == InvokeFrom.ASSISTANT_AGENT.value,
                    ~Conversation.is_deleted,
                    (
                        Conversation.parent_conversation_id.is_(None)
                        if parent_is_root
                        else Conversation.parent_conversation_id.isnot(None)
                    ),
                    valid_message,
                )
                .order_by(desc(Conversation.updated_at))
                .limit(size)
                .all()
            )

        merged = {item.id: item for item in [*_query(True), *_query(False)]}
        conversations = sorted(
            merged.values(),
            key=lambda item: (
                naive_utc_epoch(getattr(item, "updated_at", None))
            ),
            reverse=True,
        )
        if not conversations:
            return []
        conversation_ids = [item.id for item in conversations]

        # 每个会话各取最近两条消息：一次 order_by+limit 会被最活跃的会话占满，
        # 长尾会话拿到空文本、在候选里变成噪声。
        ranked_messages = (
            select(
                Message.conversation_id.label("conversation_id"),
                Message.query.label("query"),
                Message.answer.label("answer"),
                func.row_number()
                .over(
                    partition_by=Message.conversation_id,
                    order_by=desc(Message.created_at),
                )
                .label("row_no"),
            )
            .where(
                Message.conversation_id.in_(conversation_ids),
                Message.answer != "",
                ~Message.is_deleted,
            )
            .subquery()
        )
        recent_rows = self.db.session.execute(
            select(
                ranked_messages.c.conversation_id,
                ranked_messages.c.query,
                ranked_messages.c.answer,
            ).where(ranked_messages.c.row_no <= 2)
        ).all()
        recent_map: dict = {}
        for row in recent_rows:
            recent_map.setdefault(row.conversation_id, []).append(row)

        ranked_segments = (
            select(
                ConversationSegment.conversation_id.label("conversation_id"),
                ConversationSegment.summary.label("summary"),
                func.row_number()
                .over(
                    partition_by=ConversationSegment.conversation_id,
                    order_by=desc(ConversationSegment.seq),
                )
                .label("row_no"),
            )
            .where(ConversationSegment.conversation_id.in_(conversation_ids))
            .subquery()
        )
        segment_rows = self.db.session.execute(
            select(
                ranked_segments.c.conversation_id, ranked_segments.c.summary
            ).where(ranked_segments.c.row_no == 1)
        ).all()
        summary_map = {
            row.conversation_id: row.summary or "" for row in segment_rows
        }

        sessions: list[dict] = []
        for conversation in conversations:
            messages = recent_map.get(conversation.id, [])
            recent_text = " ".join(
                f"{getattr(item, 'query', '')} {getattr(item, 'answer', '')}"[:300]
                for item in messages
            )
            updated_at = getattr(conversation, "updated_at", None)
            sessions.append(
                {
                    "conversation_id": str(conversation.id),
                    "title": conversation.name or "",
                    "recent_text": recent_text,
                    "summary": summary_map.get(conversation.id, ""),
                    "updated_at": naive_utc_epoch(updated_at),
                }
            )
        return sessions

    def _llm_judge(
        self, query: str, candidates: list[dict], cfg: dict
    ) -> dict | None:
        """模型精判；未配置/异常/超时返回 None（调用方转 clarify）。"""
        try:
            from internal.service.language_model_service import LanguageModelService

            llm = LanguageModelService.get_feature_model("home_session_route")
            if llm is None:
                return None
            prompt = build_judge_prompt(query, candidates)
            timeout_ms = int(cfg.get("llm_timeout_ms") or 8000)
            raw = self._invoke_with_timeout(llm, prompt, timeout_ms)
            return parse_judge_verdict(raw)
        except Exception:
            logger.debug("主页路由精判失败（转反问）", exc_info=True)
            return None

    @staticmethod
    def _invoke_with_timeout(llm, prompt: str, timeout_ms: int) -> str:
        """有界精判执行器：超时即返回空串（调用方转反问）。

        不能用「每次请求新建线程池」：模型故障转移链可能继续跑几分钟，超时后
        线程仍在抢模型连接，并发一多会把后续请求拖到几十上百秒（真实实测）。
        这里用全局有界池 + 信号量：槽位占满时**不排队**，直接降级反问。
        """
        if not _JUDGE_SLOTS.acquire(blocking=False):
            logger.info("主页路由精判已有 2 个在途，直接转反问")
            return ""

        def _run() -> str:
            try:
                response = llm.invoke(prompt)
                return str(getattr(response, "content", response) or "")
            finally:
                _JUDGE_SLOTS.release()

        try:
            from internal.service.model_failover_context import propagate_context

            future = _JUDGE_POOL.submit(propagate_context(_run))
        except RuntimeError:
            _JUDGE_SLOTS.release()
            return ""
        try:
            return future.result(timeout=max(int(timeout_ms), 1) / 1000)
        except TimeoutError:
            logger.info("主页路由精判超时（%dms），转反问", timeout_ms)
            return ""