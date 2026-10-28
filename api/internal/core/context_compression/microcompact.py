"""Microcompact：在 full compact 之前先清理旧工具结果。

设计对齐 ZCode 的 microcompact（2026-10-29 会话上下文重构）：

- 只处理**已完成且较早**的工具结果，保留最近 N 组（按 assistant 起始轮分组）；
- 被清理的内容替换为占位符，保留 ``tool_call_id``，保证 tool_use/tool_result 配对合法；
- 只作用于「发给模型的投影」，不修改持久化 transcript；
- 节省小于阈值时不做任何改动，避免为了几个 token 制造噪音。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from internal.core.memory.token_estimate import estimate_messages_tokens

CLEARED_TOOL_RESULT_PREFIX = "[旧工具结果已清理]"
DEFAULT_KEEP_RECENT_GROUPS = 5
DEFAULT_MIN_TOKEN_SAVINGS = 256


@dataclass
class MicrocompactResult:
    messages: list[Any]
    cleared_count: int = 0
    tokens_saved: int = 0
    applied: bool = False


def _tool_result_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(item.get("text", "")) if isinstance(item, dict) else str(item)
            for item in content
        )
    return str(content or "")


def _placeholder(message: Any) -> str:
    name = str(getattr(message, "name", "") or "")
    original = _tool_result_text(message)
    size = len(original)
    suffix = f" tool={name}" if name else ""
    return f"{CLEARED_TOOL_RESULT_PREFIX}{suffix} original_chars={size}"


def _group_tool_messages(messages: list[Any]) -> list[list[int]]:
    """按 assistant 起始轮分组；返回每组中 ToolMessage 的下标。

    规则与 compact 的选择单位保持一致：一个带 ``tool_calls`` 的 AIMessage
    开启新组，其后的 ToolMessage 归入该组；没有工具调用的消息不产生组。
    """
    groups: list[list[int]] = []
    current: list[int] | None = None
    for index, message in enumerate(messages):
        msg_type = str(getattr(message, "type", "") or "")
        if msg_type == "ai" and (getattr(message, "tool_calls", None) or []):
            current = []
            groups.append(current)
            continue
        if msg_type == "tool":
            if current is None:
                # 孤立工具结果（历史裁剪遗留）：单列一组，便于后续清理。
                current = []
                groups.append(current)
            current.append(index)
    return groups


def maybe_clear_old_tool_results(
    messages: list[Any],
    *,
    keep_recent_groups: int = DEFAULT_KEEP_RECENT_GROUPS,
    min_token_savings: int = DEFAULT_MIN_TOKEN_SAVINGS,
    clear_error_results: bool = False,
) -> MicrocompactResult:
    """清理较早工具结果，返回新的消息列表（原列表不变）。"""
    if not isinstance(messages, list) or not messages:
        return MicrocompactResult(messages=messages)
    keep = max(1, int(keep_recent_groups))
    groups = _group_tool_messages(messages)
    if len(groups) <= keep:
        return MicrocompactResult(messages=messages)

    target_indices: list[int] = []
    for group in groups[:-keep]:
        for index in group:
            message = messages[index]
            if not clear_error_results and bool(getattr(message, "status", "") == "error"):
                continue
            if _tool_result_text(message).startswith(CLEARED_TOOL_RESULT_PREFIX):
                continue
            target_indices.append(index)
    if not target_indices:
        return MicrocompactResult(messages=messages)

    before_tokens = estimate_messages_tokens(messages)
    updated = list(messages)
    for index in target_indices:
        message = messages[index]
        placeholder = _placeholder(message)
        try:
            updated[index] = message.model_copy(update={"content": placeholder})
        except Exception:
            # 非 LangChain 对象或 model_copy 不可用：跳过该条，保持原样。
            continue
    after_tokens = estimate_messages_tokens(updated)
    saved = max(before_tokens - after_tokens, 0)
    if saved < max(0, int(min_token_savings)):
        return MicrocompactResult(messages=messages)

    return MicrocompactResult(
        messages=updated,
        cleared_count=len(target_indices),
        tokens_saved=saved,
        applied=True,
    )


def maybe_clear_old_tool_results_dict(
    messages: list[dict[str, Any]],
    *,
    keep_recent_groups: int = DEFAULT_KEEP_RECENT_GROUPS,
    min_token_savings: int = DEFAULT_MIN_TOKEN_SAVINGS,
) -> list[dict[str, Any]]:
    """OpenAI 形态（dict）消息的 microcompact；返回新的投影列表。"""
    if not isinstance(messages, list) or not messages:
        return messages
    keep = max(1, int(keep_recent_groups))
    groups: list[list[int]] = []
    current: list[int] | None = None
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        if role == "assistant" and message.get("tool_calls"):
            current = []
            groups.append(current)
            continue
        if role == "tool":
            if current is None:
                current = []
                groups.append(current)
            current.append(index)
    if len(groups) <= keep:
        return messages

    targets: list[int] = []
    for group in groups[:-keep]:
        for index in group:
            message = messages[index]
            content = str(message.get("content") or "")
            if content.startswith(CLEARED_TOOL_RESULT_PREFIX):
                continue
            targets.append(index)
    if not targets:
        return messages

    before = estimate_messages_tokens(messages)
    updated = [dict(message) if isinstance(message, dict) else message for message in messages]
    for index in targets:
        message = updated[index]
        original = str(message.get("content") or "")
        message["content"] = (
            f"{CLEARED_TOOL_RESULT_PREFIX} original_chars={len(original)}"
        )
    after = estimate_messages_tokens(updated)
    if max(before - after, 0) < max(0, int(min_token_savings)):
        return messages
    return updated
