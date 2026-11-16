"""会话分段与事实台账服务（上下文治理 P2）。

职责单一：
- 在用户轮边界把「上一段之后的消息」合并成一段（summary + facts）；
- 维护会话级事实台账（去重、覆盖、硬上限）；
- 为 ContextOrchestrator 提供「最近段摘要 + 历史段召回 + 台账」文本。

执行态与消息内容不在这里：消息仍在 ``message`` 表，子任务执行态仍在
``SubtaskRegistry``。本服务只写 ``conversation_segment`` 与
``conversation.fact_ledger``。
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from injector import inject
from sqlalchemy import desc
from sqlalchemy.exc import IntegrityError

from internal.core.memory.token_estimate import estimate_text_tokens
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

FACT_LEDGER_MAX_ITEMS = 40
FACT_VALUE_MAX_CHARS = 200
FACT_LEDGER_MAX_CHARS = 3000

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_WORD_RE = re.compile(r"[A-Za-z0-9_]{2,}")


@dataclass(frozen=True)
class SegmentCloseDecision:
    """一次关段判定的结果（纯数据，便于调用方记录 trigger 与日志）。"""

    close: bool
    reason: str = ""


def estimate_batch_tokens(messages: list) -> int:
    """估算一批待摘要消息的 token（query + answer，口径与上下文预算一致）。"""
    total = 0
    for message in messages or []:
        total += estimate_text_tokens(getattr(message, "query", "") or "")
        total += estimate_text_tokens(getattr(message, "answer", "") or "")
    return total


def decide_segment_close(
    message_count: int,
    est_tokens: int,
    age_hours: float,
    *,
    max_messages: int,
    max_tokens: int,
    max_age_hours: int,
    force: bool = False,
) -> SegmentCloseDecision:
    """条数 / token / 时间三选一触发关段；任一阈值为 0 表示关闭该条件。

    时间条件要求至少 2 条有回答的消息：否则「问一句就离开」的会话会被切成
    大量碎段，既浪费摘要调用，也让后续召回变碎。
    """
    if force:
        return SegmentCloseDecision(True, "force")
    if max_messages and int(message_count) >= int(max_messages):
        return SegmentCloseDecision(True, "messages")
    if max_tokens and int(est_tokens) >= int(max_tokens):
        return SegmentCloseDecision(True, "tokens")
    if (
        max_age_hours
        and int(message_count) >= 2
        and float(age_hours) >= float(max_age_hours)
    ):
        return SegmentCloseDecision(True, "age")
    return SegmentCloseDecision(False, "")


def _recall_terms(text: str) -> tuple[set[str], set[str], set[str]]:
    """提取召回用词面特征：中文单字、中文 2-gram、英文/数字词。"""
    raw = str(text or "")
    singles = set(_CJK_RE.findall(raw))
    words = {word.lower() for word in _WORD_RE.findall(raw)}
    bigrams = {
        raw[index : index + 2]
        for index in range(len(raw) - 1)
        if _CJK_RE.match(raw[index]) and _CJK_RE.match(raw[index + 1])
    }
    return singles, words, bigrams


def select_recalled_summaries(
    query: str, segments: list, *, pick: int = 3
) -> list[str]:
    """从候选段中挑与 query 最相关的摘要（词面级 + 轻微新近度）。

    刻意不引入 LLM / 向量：目标是保证「早期内容能被取到」，语义排序是后续
    独立演进项；本函数是纯函数，便于矩阵测试与跨入口复用。
    """
    if pick <= 0:
        return []
    candidates = [
        segment
        for segment in (segments or [])
        if (getattr(segment, "summary", "") or "").strip()
    ]
    if not candidates:
        return []

    q_single, q_words, q_bigrams = _recall_terms(query)
    max_seq = max(int(getattr(segment, "seq", 0) or 0) for segment in candidates) or 1

    scored: list[tuple[float, int, str]] = []
    for segment in candidates:
        summary = str(segment.summary)
        s_single, s_words, s_bigrams = _recall_terms(summary)
        score = 0.0
        if q_single or q_words:
            score += 2.0 * len(q_bigrams & s_bigrams)
            score += 1.0 * len(q_single & s_single)
            score += 1.5 * len(q_words & s_words)
        seq = int(getattr(segment, "seq", 0) or 0)
        # 新近度只做微弱加成（0–0.5），避免相关性被时间完全压制。
        score += 0.5 * (seq / max_seq)
        scored.append((score, seq, summary))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [summary for _, _, summary in scored[:pick]]


def build_fallback_summary(
    messages: list,
    *,
    max_chars: int = 1600,
    keep_recent: int = 12,
    per_item: int = 120,
) -> str:
    """摘要模型失败时的确定性降级摘要（保留最近内容，从尾部截断）。

    目的不是「好摘要」，而是**让分段边界能推进**：否则下一轮上下文会退化为
    读取整个会话（历史最大 P0 风险）。
    """
    recent = list(messages or [])[-max(keep_recent, 1) :]
    lines: list[str] = []
    for message in recent:
        query = str(getattr(message, "query", "") or "").strip()
        answer = str(getattr(message, "answer", "") or "").strip()
        if query:
            lines.append(f"用户：{query[:per_item]}")
        if answer:
            lines.append(f"助手：{answer[:per_item]}")
    text = "\n".join(lines)
    if max_chars > 0 and len(text) > max_chars:
        return text[-max_chars:]
    return text


def _truncate_head(text: str, max_tokens: int) -> str:
    """按 token 截断并保留开头（召回段按相关度排序，开头最重要）。"""
    if not text or max_tokens <= 0:
        return ""
    if _count_tokens(text) <= max_tokens:
        return text
    try:
        import tiktoken

        enc = tiktoken.get_encoding("cl100k_base")
        return enc.decode(enc.encode(text)[:max_tokens])
    except Exception:
        return text[: max_tokens * 3]


def _truncate_tail(text: str, max_tokens: int) -> str:
    """按 token 截断并保留尾部（增量总结的最新结论在末尾）。"""
    if not text or max_tokens <= 0:
        return ""
    if _count_tokens(text) <= max_tokens:
        return text
    try:
        import tiktoken

        enc = tiktoken.get_encoding("cl100k_base")
        return enc.decode(enc.encode(text)[-max_tokens:])
    except Exception:
        return text[-(max_tokens * 3) :]


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _count_tokens(text: str) -> int:
    if not text:
        return 0
    try:
        import tiktoken

        return len(tiktoken.get_encoding("cl100k_base").encode(text))
    except Exception:
        return max(len(text) // 4, 0)


@inject
@dataclass
class ContextSegmentService(BaseService):
    """分段摘要 + 事实台账。"""

    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------
    def latest_segment(self, conversation_id: UUID):
        from internal.model import ConversationSegment

        return (
            self.db.session.query(ConversationSegment)
            .filter(ConversationSegment.conversation_id == conversation_id)
            .order_by(desc(ConversationSegment.seq))
            .first()
        )

    def latest_summary(self, conversation_id: UUID) -> str:
        segment = self.latest_segment(conversation_id)
        return (segment.summary or "") if segment else ""

    def context_text(
        self,
        conversation_id: UUID,
        query: str = "",
        *,
        max_tokens: int = 1500,
        recall_limit: int = 3,
        recall_scan: int = 40,
    ) -> str:
        """事实台账 + 上一段摘要 + 召回的历史段摘要 + 交接摘要（有界）。

        预算分配（顺序即优先级）：
        1. 事实台账与轮换交接摘要先占（短、稳定）；
        2. 上一段摘要保底；
        3. 剩余预算给「更早的召回段」，按相关度顺序截断。

        历史缺陷：早期实现把召回段放最前、再对全文做尾部裁剪，预算紧张时
        **召回内容永远先被丢掉**，与「跨段召回」的目标直接冲突。
        """
        from internal.model import ConversationSegment

        scan = max(int(recall_scan or 0), max(1, recall_limit) + 2)
        segments = (
            self.db.session.query(ConversationSegment)
            .filter(ConversationSegment.conversation_id == conversation_id)
            .order_by(desc(ConversationSegment.seq))
            .limit(scan)
            .all()
        )
        handoff, facts = self._render_memory_blocks(conversation_id)
        fixed_parts = [part for part in (handoff, facts) if part]
        if not segments:
            return "\n\n".join(fixed_parts).strip()

        latest = segments[0]
        picked = select_recalled_summaries(
            query, segments[1:], pick=max(0, recall_limit - 1)
        )
        fixed_text = "\n\n".join(fixed_parts)
        fixed_tokens = _count_tokens(fixed_text)
        remaining = max(max_tokens - fixed_tokens, 0)

        # 召回段预留固定比例预算（默认 35%）：避免「上一段摘要很长」时把跨段
        # 召回挤成 0——这正是「单会话越用越记不住」的根因之一。
        recalled_text = ""
        if picked and remaining > 0:
            recalled_budget = max(int(remaining * 0.35), 0)
            if recalled_budget > 0:
                recalled_text = _truncate_head(
                    "【更早的对话摘要】\n" + "\n".join(picked), recalled_budget
                )
        recalled_tokens = _count_tokens(recalled_text)

        latest_budget = max(remaining - recalled_tokens, 0)
        latest_text = ""
        if latest.summary and latest_budget > 0:
            # 前缀单独保留：截断只作用于摘要本体，避免把「上一段对话摘要」标题裁掉。
            prefix = "【上一段对话摘要】\n"
            body_budget = max(latest_budget - _count_tokens(prefix), 0)
            body = _truncate_tail(latest.summary, body_budget)
            if body:
                latest_text = prefix + body

        parts = [part for part in (recalled_text, latest_text, fixed_text) if part]
        return "\n\n".join(parts).strip()

    # ------------------------------------------------------------------
    # 写入：事实台账
    # ------------------------------------------------------------------
    def merge_facts(self, conversation, new_facts: Any) -> dict:
        """合并事实台账；``new_facts`` 支持 dict 或 [{"key","value"}]。"""
        items = self._normalize_facts(new_facts)
        if not items:
            return dict(getattr(conversation, "fact_ledger", None) or {})
        ledger = dict(getattr(conversation, "fact_ledger", None) or {})
        existing = list(ledger.get("items") or [])
        by_key = {str(item.get("key")): item for item in existing if isinstance(item, dict)}
        for key, value in items:
            by_key.pop(key, None)
            by_key[key] = {"key": key, "value": value}
        merged = list(by_key.values())[-FACT_LEDGER_MAX_ITEMS:]
        # 总字符上限：从最旧开始丢，保证台账不会挤占上下文。
        total = 0
        kept: list[dict] = []
        for item in reversed(merged):
            size = len(str(item.get("key", ""))) + len(str(item.get("value", "")))
            if total + size > FACT_LEDGER_MAX_CHARS and kept:
                break
            total += size
            kept.append(item)
        ledger["items"] = list(reversed(kept))
        return ledger

    @staticmethod
    def _normalize_facts(new_facts: Any) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        if isinstance(new_facts, dict):
            for key, value in new_facts.items():
                pairs.append((str(key).strip(), str(value).strip()))
        elif isinstance(new_facts, list):
            for item in new_facts:
                if not isinstance(item, dict):
                    continue
                pairs.append(
                    (str(item.get("key") or "").strip(), str(item.get("value") or "").strip())
                )
        return [
            (key[:80], value[:FACT_VALUE_MAX_CHARS])
            for key, value in pairs
            if key and value
        ]

    def _render_memory_blocks(self, conversation_id: UUID) -> tuple[str, str]:
        """一次查询返回 (轮换交接摘要块, 事实台账块)，避免重复读会话行。"""
        from internal.model import Conversation

        conversation = (
            self.db.session.query(Conversation)
            .filter(Conversation.id == conversation_id)
            .first()
        )
        if conversation is None:
            return "", ""
        handoff = ""
        summary = str(getattr(conversation, "handoff_summary", "") or "").strip()
        if summary:
            handoff = "【轮换前的会话摘要】\n" + summary
        items = list((getattr(conversation, "fact_ledger", None) or {}).get("items") or [])
        if not items:
            return handoff, ""
        lines = [
            f"- {item.get('key')}: {item.get('value')}"
            for item in items
            if isinstance(item, dict)
        ]
        return handoff, "【已确认的事实】\n" + "\n".join(lines)

    # ------------------------------------------------------------------
    # 写入：关段
    # ------------------------------------------------------------------
    def close_segment(
        self,
        conversation,
        *,
        summary: str,
        facts: Any,
        end_message_id: UUID,
        trigger: str = "pressure",
    ) -> Any:
        """单事务写入段 + 合并台账；重复 seq 时返回已有段（幂等）。"""
        from internal.model import ConversationSegment

        summary = (summary or "").strip()
        if not summary:
            return None
        latest = self.latest_segment(conversation.id)
        next_seq = (int(latest.seq) + 1) if latest else 1
        start_message_id = getattr(latest, "end_message_id", None) if latest else None
        segment = ConversationSegment(
            conversation_id=conversation.id,
            seq=next_seq,
            start_message_id=start_message_id,
            end_message_id=end_message_id,
            summary=summary,
            facts={"items": [{"key": k, "value": v} for k, v in self._normalize_facts(facts)]},
            token_count=_count_tokens(summary),
            trigger=trigger,
        )
        try:
            with self.db.auto_commit():
                self.db.session.add(segment)
                conversation.fact_ledger = self.merge_facts(conversation, facts)
        except IntegrityError:
            self.db.session.rollback()
            logger.info("分段并发已存在，跳过本次写入 conversation=%s", conversation.id)
            return self.latest_segment(conversation.id)
        return segment

    def set_manual_summary(self, conversation_id: UUID, summary: str) -> bool:
        """管理端/调试面手动写入摘要（作为一条 manual 段）。"""
        from internal.model import Conversation, Message

        conversation = (
            self.db.session.query(Conversation)
            .filter(Conversation.id == conversation_id)
            .first()
        )
        if conversation is None:
            return False
        last_message = (
            self.db.session.query(Message)
            .filter(Message.conversation_id == conversation_id, Message.is_deleted == False)
            .order_by(desc(Message.created_at))
            .first()
        )
        if last_message is None:
            return False
        return (
            self.close_segment(
                conversation,
                summary=summary,
                facts={},
                end_message_id=last_message.id,
                trigger="manual",
            )
            is not None
        )

    # ------------------------------------------------------------------
    # 轮后触发
    # ------------------------------------------------------------------
    def maybe_close_after_turn(
        self,
        conversation_id: UUID,
        *,
        account_id: UUID | None = None,
        force: bool = False,
        trigger: str = "",
        custom_instructions: str | None = None,
    ) -> dict[str, Any] | None:
        """在用户轮边界判断是否需要关段；需要时生成摘要并写入。

        触发阈值来自 admin ``global_control_config.context_budget``：
        ``segment_close_max_messages`` / ``segment_close_max_tokens`` /
        ``segment_close_max_age_hours``（任一为 0 表示关闭该条件）。
        """
        from internal.model import Conversation, Message
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        cfg = GlobalControlConfigService.get_context_budget()
        max_messages = int(cfg.get("segment_close_max_messages") or 0)
        max_tokens = int(cfg.get("segment_close_max_tokens") or 0)
        max_age_hours = int(cfg.get("segment_close_max_age_hours") or 0)
        summary_max_chars = int(cfg.get("summary_max_chars") or 0)

        conversation = (
            self.db.session.query(Conversation)
            .filter(Conversation.id == conversation_id)
            .first()
        )
        if conversation is None:
            return None
        latest = self.latest_segment(conversation_id)
        end_message_id = getattr(latest, "end_message_id", None) if latest else None
        end_created_at = None
        if end_message_id:
            end_message = (
                self.db.session.query(Message.created_at)
                .filter(Message.id == end_message_id)
                .first()
            )
            end_created_at = end_message[0] if end_message else None

        query = self.db.session.query(Message).filter(
            Message.conversation_id == conversation_id,
            Message.is_deleted == False,
            Message.answer != "",
        )
        if end_created_at is not None:
            query = query.filter(Message.created_at > end_created_at)
        messages = query.order_by(Message.created_at.asc()).limit(120).all()
        if len(messages) < 2:
            return None

        # 时间条件以「上一段结束」为基准；没有段时以最早待摘要消息为基准。
        anchor = end_created_at or getattr(messages[0], "created_at", None)
        age_hours = 0.0
        if anchor is not None:
            age_hours = max((_utcnow_naive() - anchor).total_seconds() / 3600, 0.0)

        decision = decide_segment_close(
            len(messages),
            estimate_batch_tokens(messages),
            age_hours,
            max_messages=max_messages,
            max_tokens=max_tokens,
            max_age_hours=max_age_hours,
            force=force,
        )
        if not decision.close:
            return None
        effective_trigger = trigger or decision.reason

        previous_summary = (latest.summary or "") if latest else ""
        new_summary = self._summarize_batch(
            previous_summary,
            messages,
            account_id=account_id,
            custom_instructions=custom_instructions,
        )
        if new_summary:
            if summary_max_chars > 0 and len(new_summary) > summary_max_chars:
                # 尾部截断：增量总结的最新结论在末尾，从头部截会丢最新决策
                # （与 handoff_summary 的截断方向保持一致）。
                new_summary = new_summary[-summary_max_chars:]
        else:
            # 摘要模型不可用时不能停在这里：边界不推进会让下一轮上下文退化为
            # 读取整个会话（历史 P0 风险）。用确定性摘要兜底，保证边界必然推进。
            new_summary = build_fallback_summary(
                messages, max_chars=summary_max_chars or 1600
            )
            effective_trigger = "degraded"
            logger.warning(
                "分段摘要为空，改用降级摘要推进边界 conversation=%s pending=%s",
                conversation_id,
                len(messages),
            )
        if not new_summary:
            return None
        facts = self._extract_facts(messages, account_id=account_id)
        segment = self.close_segment(
            conversation,
            summary=new_summary,
            facts=facts,
            end_message_id=messages[-1].id,
            trigger=effective_trigger,
        )
        return {
            "segment_seq": getattr(segment, "seq", None),
            "summarized_messages": len(messages),
            "summary_tokens": _count_tokens(new_summary),
            "facts": len(facts or []),
            "trigger": effective_trigger,
        }

    # ------------------------------------------------------------------
    # LLM
    # ------------------------------------------------------------------
    def _summarize_batch(
        self,
        previous_summary: str,
        messages: list,
        *,
        account_id=None,
        custom_instructions: str | None = None,
    ) -> str:
        try:
            from langchain_core.prompts import ChatPromptTemplate

            from internal.service.conversation_service import ConversationService
            from internal.service.system_prompt_library_service import (
                SystemPromptLibraryService,
            )

            llm = ConversationService._load_summary_llm()
            if llm is None:
                return ""
            template = SystemPromptLibraryService().get_prompt_or_default(
                "conversation_summarizer_template"
            )
            prompt = ChatPromptTemplate.from_template(template)
            lines: list[str] = []
            for message in messages:
                if message.query:
                    lines.append(f"Human: {message.query}")
                if message.answer:
                    lines.append(f"AI: {message.answer}")
            new_lines = "\n".join(lines)
            if custom_instructions:
                new_lines = (
                    f"[用户手动压缩要求]\n{custom_instructions}\n\n{new_lines}"
                )
            summary, tokens = self._invoke_with_usage(
                prompt, llm, {"summary": previous_summary, "new_lines": new_lines}
            )
            self._charge_summary(account_id, tokens)
            return summary.strip()
        except Exception:
            logger.warning("分段摘要生成失败，保留原文", exc_info=True)
            return ""

    def _extract_facts(self, messages: list, *, account_id=None) -> list[dict[str, str]]:
        try:
            from internal.service.conversation_service import ConversationService
            from internal.service.system_prompt_library_service import (
                SystemPromptLibraryService,
            )

            llm = ConversationService._load_summary_llm()
            if llm is None:
                return []
            template = SystemPromptLibraryService().get_prompt_or_default(
                "conversation_facts_extractor"
            )
            conversation = "\n".join(
                f"Human: {m.query}\nAI: {m.answer}" for m in messages if m.answer
            )
            # 提示词里含 JSON 花括号，不能走 ChatPromptTemplate（会把 {"facts": ...}
            # 当成模板变量）。直接字符串替换后调用模型。
            prompt_text = str(template).replace("{conversation}", conversation)
            raw, tokens = self._invoke_text_with_usage(llm, prompt_text)
            self._charge_summary(account_id, tokens)
            raw = raw.strip()
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                return []
            data = json.loads(match.group(0))
            items = data.get("facts") if isinstance(data, dict) else data
            normalized = self._normalize_facts(items)
            return [{"key": key, "value": value} for key, value in normalized]
        except Exception:
            logger.debug("事实抽取失败（不阻塞分段）", exc_info=True)
            return []

    @staticmethod
    def _invoke_text_with_usage(llm, prompt_text: str) -> tuple[str, int]:
        """直接文本 prompt 调用模型并返回 (文本, 实际 token 用量)。"""
        try:
            from internal.core.agent.usage_utils import _UsageTrackingHandler

            handler = _UsageTrackingHandler()
            response = llm.invoke(prompt_text, config={"callbacks": [handler]})
            content = getattr(response, "content", response)
            return str(content or ""), int(handler.total_tokens or 0)
        except Exception:
            response = llm.invoke(prompt_text)
            content = getattr(response, "content", response)
            raw = str(content or "")
            return raw, _count_tokens(raw) + _count_tokens(prompt_text)

    @staticmethod
    def _invoke_with_usage(prompt, llm, payload: dict) -> tuple[str, int]:
        """调用摘要模型并返回 (文本, 实际 token 用量)。"""
        from langchain_core.output_parsers import StrOutputParser

        chain = prompt | llm | StrOutputParser()
        try:
            from internal.core.agent.usage_utils import _UsageTrackingHandler

            handler = _UsageTrackingHandler()
            text = chain.invoke(payload, config={"callbacks": [handler]})
            return str(text or ""), int(handler.total_tokens or 0)
        except Exception:
            text = chain.invoke(payload)
            raw = str(text or "")
            return raw, _count_tokens(raw) + _count_tokens(str(payload))

    @staticmethod
    def _charge_summary(account_id, token_count: int) -> None:
        """分段摘要/事实抽取按 conversation_summary 计费（失败不影响主流程）。"""
        if not account_id or token_count <= 0:
            return
        try:
            from app.http.module import injector

            from internal.core.agent.usage_utils import charge_for_feature
            from internal.service.credit_service import CreditService

            charge_for_feature(
                injector.get(CreditService),
                account_id,
                "conversation_summary",
                token_count,
            )
        except Exception:
            logger.debug("分段摘要计费失败（不影响主流程）", exc_info=True)
