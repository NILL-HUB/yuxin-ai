"""本轮动态上下文（TurnContext）的统一契约与装配。

缓存命中要求「system + history」构成稳定前缀。记忆召回、用户目标与当前时间每轮
都会变，一旦写进 system 就会让其后所有历史消息落在变化前缀之后，provider 的前缀
缓存永远无法跨轮命中。因此这些动态内容统一由本模块组织成 `TurnContext`，并拼到
**当前用户消息**里（`prepend_turn_context`）。

单一权威：
- `TurnContext.build()`：按 `ConversationProfile.memory_scope` 过滤各 section，
  统一顺序为 长期记忆 → 用户长期记忆 → 用户长期目标 → 当前时间；
- `TurnContext.render()`：唯一渲染口径（标签块 + 当前时间区段）；
- `TurnContext.trace()`：可观测元数据（kind/tag/source/chars，不含正文，避免日志泄漏 PII）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from internal.core.agent.business_time import build_current_time_context
from internal.core.agent.conversation_profiles import (
    MemoryScope,
    require_conversation_profile,
)

logger = logging.getLogger(__name__)

_MEMORY_TAGS = "长期记忆|用户长期记忆|用户长期目标"
_EMPTY_MEMORY_BLOCK_PATTERN = re.compile(rf"\n?<({_MEMORY_TAGS})>\s*</\1>\n?")
_MEMORY_BLOCK_PATTERN = re.compile(rf"<({_MEMORY_TAGS})>.*?</\1>", re.DOTALL)
_CURRENT_TIME_HEADER = "## 当前时间（重要）"

_MEMORY_SCOPES = frozenset(
    {
        MemoryScope.USER_ACCOUNT,
        MemoryScope.APP_OWNER_OR_CALLER,
        MemoryScope.DEBUG_RECALL,
    }
)


@dataclass(frozen=True)
class TurnContextSection:
    """一个已通过入口策略过滤的动态上下文 section。"""

    kind: str
    tag: str
    text: str
    source: str


@dataclass(frozen=True)
class TurnContext:
    """一轮对话的动态上下文（单一权威模型）。"""

    entry_kind: str
    sections: tuple[TurnContextSection, ...]

    @classmethod
    def build(
        cls,
        *,
        entry_kind: str = "assistant_agent",
        long_term_memory: str = "",
        user_memory: str = "",
        user_goals: str = "",
        current_time: str | None = None,
    ) -> "TurnContext":
        profile = require_conversation_profile(entry_kind)
        memory_allowed = profile.memory_scope in _MEMORY_SCOPES
        goals_allowed = profile.memory_scope is MemoryScope.USER_ACCOUNT

        sections: list[TurnContextSection] = []

        def add(kind: str, tag: str, source: str, value: str, allowed: bool = True) -> None:
            text = str(value or "").strip()
            if not allowed or not text:
                return
            sections.append(
                TurnContextSection(
                    kind=kind,
                    tag=tag,
                    text=text,
                    source=source,
                )
            )

        add(
            "long_term_memory",
            "长期记忆",
            "distant_summary",
            long_term_memory,
            memory_allowed,
        )
        add(
            "user_memory",
            "用户长期记忆",
            "user_memory_recall",
            user_memory,
            memory_allowed,
        )
        add(
            "user_goals",
            "用户长期目标",
            "user_goal_service",
            user_goals,
            goals_allowed,
        )
        time_text = build_current_time_context() if current_time is None else current_time
        add("current_time", "", "business_time", time_text, True)

        context = cls(entry_kind=entry_kind, sections=tuple(sections))
        logger.debug(
            "turn_context built entry_kind=%s sections=%s",
            entry_kind,
            context.trace(),
        )
        return context

    def render(self) -> str:
        parts: list[str] = []
        for section in self.sections:
            text = str(section.text or "").strip()
            if not text:
                continue
            if section.tag:
                parts.append(f"<{section.tag}>\n{text}\n</{section.tag}>")
            else:
                parts.append(text)
        return "\n\n".join(parts)

    def trace(self) -> list[dict[str, Any]]:
        """可观测元数据（不含正文，便于日志/ledger，不泄漏用户内容）。"""
        return [
            {
                "kind": section.kind,
                "tag": section.tag,
                "source": section.source,
                "chars": len(section.text),
            }
            for section in self.sections
        ]


def strip_turn_context(content: str) -> str:
    """从已注入本轮上下文的用户消息中还原原始诉求。

    审批续跑、失败重试等场景需要的是用户真正说的话，而不是每轮都会变的
    「长期记忆 + 用户长期目标 + 当前时间」前缀。历史上直接把整段注入内容当作
    user_query 存进审批记录，续跑时 Agent 会看到一大段记忆摘要，反而回头问用户
    「你要我做什么」（2026-11-04 真实走查复现）。
    """
    text = _MEMORY_BLOCK_PATTERN.sub("", str(content or "")).strip()
    if _CURRENT_TIME_HEADER not in text:
        return text
    before, after = text.split(_CURRENT_TIME_HEADER, 1)
    # 时间区段是紧跟在标题后的第一段（当前时间 + 换算规则），原始诉求在空行之后。
    _, separator, tail = after.partition("\n\n")
    if separator and tail.strip():
        return tail.strip()
    # 没有原始诉求时宁可回退到记忆块之前的内容，也不要返回时间说明。
    return before.strip()


def strip_empty_memory_blocks(system_prompt: str) -> str:
    """删除模板里渲染为空的记忆占位块（动态上下文已移到用户消息）。

    只处理已知的记忆类标签，避免误删管理员自定义的其他空块。
    """
    return _EMPTY_MEMORY_BLOCK_PATTERN.sub("\n", str(system_prompt or "")).strip()


def build_turn_context_model(
    *,
    long_term_memory: str = "",
    user_memory: str = "",
    user_goals: str = "",
    entry_kind: str = "assistant_agent",
    current_time: str | None = None,
) -> TurnContext:
    """构建 TurnContext 模型（调用方需要 trace/log 时使用）。"""
    return TurnContext.build(
        entry_kind=entry_kind,
        long_term_memory=long_term_memory,
        user_memory=user_memory,
        user_goals=user_goals,
        current_time=current_time,
    )


def build_turn_context(
    *,
    long_term_memory: str = "",
    user_memory: str = "",
    user_goals: str = "",
    entry_kind: str = "assistant_agent",
    current_time: str | None = None,
) -> str:
    """组装本轮动态上下文：长期记忆 + 用户长期记忆 + 用户长期目标 + 当前时间。"""
    return build_turn_context_model(
        long_term_memory=long_term_memory,
        user_memory=user_memory,
        user_goals=user_goals,
        entry_kind=entry_kind,
        current_time=current_time,
    ).render()


def prepend_turn_context(content: Any, context: str) -> Any:
    """把动态上下文拼到用户消息内容之前，兼容纯文本与多模态 content。"""
    if not context:
        return content
    if isinstance(content, str):
        return f"{context}\n\n{content}" if content else context
    if isinstance(content, list):
        return [{"type": "text", "text": context}, *content]
    return f"{context}\n\n{content}"
