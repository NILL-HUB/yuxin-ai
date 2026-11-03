"""本轮动态上下文的组装：记忆与时间放用户消息，不放 system。

缓存命中要求「system + history」构成稳定前缀。记忆召回与当前时间每轮都会变，
一旦写进 system，就会让其后所有历史消息落在变化前缀之后，provider 的前缀缓存
永远无法跨轮命中。因此这两类内容统一由本模块拼到**当前用户消息**里。
"""

from __future__ import annotations

import re
from typing import Any

from internal.core.agent.business_time import build_current_time_context

_EMPTY_MEMORY_BLOCK_PATTERN = re.compile(r"\n?<(长期记忆|用户长期记忆)>\s*</\1>\n?")


def strip_empty_memory_blocks(system_prompt: str) -> str:
    """删除模板里渲染为空的记忆占位块（记忆已移到用户消息）。

    只处理已知的两个记忆标签，避免误删管理员自定义的其他空块。
    """
    return _EMPTY_MEMORY_BLOCK_PATTERN.sub("\n", str(system_prompt or "")).strip()


def build_turn_context(*, long_term_memory: str = "", user_memory: str = "") -> str:
    """组装本轮动态上下文：长期记忆 + 用户长期记忆 + 当前时间。"""
    parts: list[str] = []
    if long_term_memory:
        parts.append(f"<长期记忆>\n{long_term_memory}\n</长期记忆>")
    if user_memory:
        parts.append(f"<用户长期记忆>\n{user_memory}\n</用户长期记忆>")
    time_context = build_current_time_context()
    if time_context:
        parts.append(time_context)
    return "\n\n".join(parts)


def prepend_turn_context(content: Any, context: str) -> Any:
    """把动态上下文拼到用户消息内容之前，兼容纯文本与多模态 content。"""
    if not context:
        return content
    if isinstance(content, str):
        return f"{context}\n\n{content}" if content else context
    if isinstance(content, list):
        return [{"type": "text", "text": context}, *content]
    return f"{context}\n\n{content}"
