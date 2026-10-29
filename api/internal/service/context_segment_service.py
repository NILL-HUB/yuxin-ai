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

from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

FACT_LEDGER_MAX_ITEMS = 40
FACT_VALUE_MAX_CHARS = 200
FACT_LEDGER_MAX_CHARS = 3000
DEFAULT_MIN_MESSAGES = 60
DEFAULT_ACTIVE_RATIO = 0.85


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
    ) -> str:
        """最近段摘要 + 召回的历史段摘要 + 事实台账（有界）。"""
        from internal.model import Conversation, ConversationSegment

        segments = (
            self.db.session.query(ConversationSegment)
            .filter(ConversationSegment.conversation_id == conversation_id)
            .order_by(desc(ConversationSegment.seq))
            .limit(max(1, recall_limit) + 2)
            .all()
        )
        if not segments:
            return self._render_facts(conversation_id)
        latest = segments[0]
        older = segments[1:]
        # 简易召回：按 query 与摘要的共现字符打分；同分按新→旧。
        query_terms = {ch for ch in str(query or "") if not ch.isspace()}
        scored = []
        for seg in older:
            summary = seg.summary or ""
            overlap = len(query_terms & set(summary)) if query_terms else 0
            scored.append((overlap, seg.seq, summary))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        picked = [item[2] for item in scored[: max(0, recall_limit - 1)] if item[2]]

        parts: list[str] = []
        if picked:
            parts.append("【更早的对话摘要】\n" + "\n".join(picked))
        if latest.summary:
            parts.append("【上一段对话摘要】\n" + latest.summary)
        facts = self._render_facts(conversation_id)
        if facts:
            parts.append(facts)
        text = "\n\n".join(parts).strip()
        # 保留尾部（最新摘要与台账），避免旧段挤掉当前上下文。
        if _count_tokens(text) > max_tokens:
            try:
                import tiktoken

                enc = tiktoken.get_encoding("cl100k_base")
                text = enc.decode(enc.encode(text)[-max_tokens:])
            except Exception:
                text = text[-(max_tokens * 3):]
        return text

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

    def _render_facts(self, conversation_id: UUID) -> str:
        from internal.model import Conversation

        conversation = (
            self.db.session.query(Conversation)
            .filter(Conversation.id == conversation_id)
            .first()
        )
        items = list((getattr(conversation, "fact_ledger", None) or {}).get("items") or [])
        if not items:
            return ""
        lines = [
            f"- {item.get('key')}: {item.get('value')}"
            for item in items
            if isinstance(item, dict)
        ]
        return "【已确认的事实】\n" + "\n".join(lines)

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
        min_messages: int = DEFAULT_MIN_MESSAGES,
        active_ratio: float = DEFAULT_ACTIVE_RATIO,
        force: bool = False,
        trigger: str = "pressure",
        custom_instructions: str | None = None,
    ) -> dict[str, Any] | None:
        """在用户轮边界判断是否需要关段；需要时生成摘要并写入。"""
        from internal.model import Conversation, Message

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

        if not force and len(messages) < min_messages:
            return None

        previous_summary = (latest.summary or "") if latest else ""
        new_summary = self._summarize_batch(
            previous_summary,
            messages,
            account_id=account_id,
            custom_instructions=custom_instructions,
        )
        if not new_summary:
            logger.warning(
                "分段摘要为空，保留原文 conversation=%s pending=%s",
                conversation_id,
                len(messages),
            )
            return None
        facts = self._extract_facts(messages, account_id=account_id)
        segment = self.close_segment(
            conversation,
            summary=new_summary,
            facts=facts,
            end_message_id=messages[-1].id,
            trigger=trigger,
        )
        return {
            "segment_seq": getattr(segment, "seq", None),
            "summarized_messages": len(messages),
            "summary_tokens": _count_tokens(new_summary),
            "facts": len(facts or []),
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
