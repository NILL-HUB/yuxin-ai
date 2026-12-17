"""上下文编排器（单一权威入口）。

所有需要「历史 + 摘要 + 预算」的执行入口（assistant / direct_answer /
app_debug / intent_recognition）都从这里取上下文，禁止在调用点自行裁剪。

P1 阶段编排器复用 ``TokenBufferMemory`` 的读取与裁剪实现（保证行为等价），
但预算、账本与压缩决策由本模块统一产出；P2 会把内部实现替换为
``conversation_segment`` + 事实台账，调用方无需再改。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from internal.core.context.budget import ContextBudget
from internal.core.context.ledger import ContextLedger
from internal.core.memory.token_estimate import (
    estimate_messages_tokens,
    estimate_text_tokens,
    resolve_baseline_tokens,
)

logger = logging.getLogger(__name__)


@dataclass
class PromptBundle:
    """一轮上下文构建结果：调用方只消费本对象。"""

    recent_messages: list[Any] = field(default_factory=list)
    distant_summary: str = ""
    combined_token_count: int = 0
    budget: ContextBudget | None = None
    ledger: dict[str, Any] = field(default_factory=dict)


@dataclass
class CompactDecision:
    should_compact: bool
    token_count: int
    threshold: int
    token_source: str
    reason: str = ""


@dataclass
class ContextOrchestrator:
    """上下文构建唯一入口。"""

    db: Any
    conversation: Any = None
    model_instance: Any = None
    language_model_service: Any = None

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------
    def build_turn(
        self,
        conversation_id=None,
        query: str = "",
        account=None,
        *,
        provider_input_tokens: int | None = None,
        message_id: str | None = None,
    ) -> PromptBundle:
        from internal.core.memory.token_buffer_memory import TokenBufferMemory
        from internal.service.context_segment_service import ContextSegmentService

        conversation_id = conversation_id or getattr(self.conversation, "id", None)
        budget = ContextBudget.from_model(
            self.model_instance, self.language_model_service
        )
        memory = TokenBufferMemory(
            db=self.db,
            conversation=self.conversation,
            model_instance=self.model_instance,
            language_model_service=self.language_model_service,
        )
        segment_service = ContextSegmentService(db=self.db)
        latest_segment = (
            segment_service.latest_segment(conversation_id) if conversation_id else None
        )
        boundary_message_id = (
            getattr(latest_segment, "end_message_id", None) if latest_segment else None
        )
        # append-only（2026-11-03）：有分段边界时取边界之后的全部消息，无边界时取
        # 会话全部消息；不再用固定条数滑动窗口。固定窗口每轮从头部丢消息，会让
        # system 之后的整段历史前缀逐轮错位，provider 前缀缓存永远无法跨轮命中。
        # 上下文预算仍由 `_trim_recent_messages` 统一裁剪（预算保护，不是常规裁剪）。
        if boundary_message_id:
            recent = memory.extract_recent_after(
                conversation_id, boundary_message_id, limit=None
            )
        else:
            recent = memory.extract_recent(conversation_id, limit=None)
        recent = memory._trim_recent_messages(recent, budget.recent)
        summary = (
            segment_service.context_text(
                conversation_id,
                query,
                max_tokens=budget.summary,
                recall_limit=3,
                recall_scan=int(
                    (budget.configured or {}).get("segment_recall_scan") or 40
                ),
            )
            if conversation_id
            else ""
        )
        recent_tokens = estimate_messages_tokens(recent)
        summary_tokens = estimate_text_tokens(summary)
        total, token_source = resolve_baseline_tokens(
            provider_input_tokens, recent
        )
        if provider_input_tokens is None:
            total = recent_tokens + summary_tokens

        ledger = ContextLedger.build(
            budget,
            model=str(getattr(self.model_instance, "model_name", "") or ""),
            actual={
                "recent": recent_tokens,
                "summary": summary_tokens,
                "task_state": 0,
                "persona": 0,
                "tools": 0,
            },
            actions={
                "compacted": bool(latest_segment),
                "segment_seq": getattr(latest_segment, "seq", 0),
            },
            token_source=token_source,
        )
        ledger_dict = ledger.to_dict()
        self._log_ledger(conversation_id, ledger_dict)
        if message_id:
            self._persist_ledger(message_id, ledger_dict)

        return PromptBundle(
            recent_messages=recent,
            distant_summary=summary,
            combined_token_count=total,
            budget=budget,
            ledger=ledger_dict,
        )

    # ------------------------------------------------------------------
    # 调试/轻量历史（不做摘要，只要最近 N 轮）
    # ------------------------------------------------------------------
    def build_history(
        self,
        *,
        message_limit: int = 10,
        max_token_limit: int = 2000,
    ) -> list[Any]:
        from internal.core.memory.token_buffer_memory import TokenBufferMemory

        memory = TokenBufferMemory(
            db=self.db,
            conversation=self.conversation,
            model_instance=self.model_instance,
            language_model_service=self.language_model_service,
        )
        return memory.get_history_prompt_messages(
            max_token_limit=max_token_limit,
            message_limit=message_limit,
        )

    # ------------------------------------------------------------------
    # 压缩决策
    # ------------------------------------------------------------------
    def should_compact(
        self,
        messages: list[Any] | None = None,
        *,
        provider_input_tokens: int | None = None,
    ) -> CompactDecision:
        budget = ContextBudget.from_model(
            self.model_instance, self.language_model_service
        )
        total, source = resolve_baseline_tokens(provider_input_tokens, messages or [])
        threshold = max(
            budget.effective_window - budget.compact_buffer_tokens, 0
        )
        should = total >= threshold
        return CompactDecision(
            should_compact=should,
            token_count=total,
            threshold=threshold,
            token_source=source,
            reason="above_threshold" if should else "below_threshold",
        )

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    @staticmethod
    def _log_ledger(conversation_id: Any, ledger: dict[str, Any]) -> None:
        try:
            logger.debug(
                "context_ledger conversation=%s used=%s/%s ratio=%s source=%s",
                conversation_id,
                ledger.get("used_tokens"),
                ledger.get("effective_window"),
                ledger.get("usage_ratio"),
                ledger.get("token_source"),
            )
            if float(ledger.get("usage_ratio") or 0) >= 0.95:
                logger.warning(
                    "上下文使用率超过 95%%（conversation=%s, used=%s）",
                    conversation_id,
                    ledger.get("used_tokens"),
                )
        except Exception:
            pass

    def _persist_ledger(self, message_id: str, ledger: dict[str, Any]) -> None:
        """把账本挂到消息上（列不存在时静默跳过，便于分阶段迁移）。"""
        try:
            from internal.model import Message

            self.db.session.query(Message).filter(Message.id == message_id).update(
                {Message.context_ledger: ledger}, synchronize_session=False
            )
            self.db.session.commit()
        except Exception:
            logger.debug("持久化 context_ledger 失败", exc_info=True)

    @staticmethod
    def merge_message_ledger_section(
        db: Any, message_id: Any, key: str, payload: dict[str, Any]
    ) -> None:
        """向消息的 context_ledger 合并一个分区（如 ``turn_context``），失败静默。

        与 `_persist_ledger` 共用同一持久化位置；合并而非覆盖，避免丢掉
        `build_turn` 已写入的 recent/summary 等账本数据。
        """
        if not message_id or not key or not isinstance(payload, dict):
            return
        try:
            from internal.model import Message

            row = (
                db.session.query(Message)
                .filter(Message.id == message_id)
                .one_or_none()
            )
            existing = dict(getattr(row, "context_ledger", None) or {})
            existing[key] = payload
            db.session.query(Message).filter(Message.id == message_id).update(
                {Message.context_ledger: existing}, synchronize_session=False
            )
            db.session.commit()
        except Exception:
            logger.debug("持久化 context_ledger.%s 失败", key, exc_info=True)


def format_history_text(
    messages: list[Any] | None,
    *,
    max_chars: int = 2400,
    max_turns: int = 6,
) -> str:
    """把近期原文压成「用户：…/助手：…」文本，供指挥官判断指代与上下文。

    为什么指挥官需要历史：像「上一轮你列出的第一个文件是什么」这类请求，
    决策层看不到上一轮内容时只能判成「需澄清/无法回答」，执行层再怎么带
    历史也补救不了（2026-11-14 实测：该轮被判 reject_or_confirm）。

    放在模块级（而非 ContextOrchestrator 静态方法）：主对话链路会在测试
    或其他入口替换 ``ContextOrchestrator`` 名称，格式化是纯函数，不应被
    构造替身牵连。
    """
    if not messages:
        return ""
    from langchain_core.messages import AIMessage, HumanMessage

    def _text(content: Any) -> str:
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
            return "\n".join(part for part in parts if part).strip()
        return str(content or "").strip()

    pairs: list[tuple[str, str]] = []
    pending_user = ""
    for message in messages:
        if isinstance(message, HumanMessage):
            if pending_user:
                pairs.append((pending_user, ""))
            pending_user = _text(message.content)
        elif isinstance(message, AIMessage):
            pairs.append((pending_user, _text(message.content)))
            pending_user = ""
    if pending_user:
        pairs.append((pending_user, ""))
    if not pairs:
        return ""

    pairs = pairs[-max_turns:]
    per_item = max(max_chars // max(len(pairs) * 2, 1) - 8, 80)
    lines: list[str] = []
    for user_text, ai_text in pairs:
        if user_text:
            lines.append(f"用户：{user_text[:per_item]}")
        if ai_text:
            lines.append(f"助手：{ai_text[:per_item]}")
    text = "\n".join(lines)
    return text[-max_chars:] if len(text) > max_chars else text
