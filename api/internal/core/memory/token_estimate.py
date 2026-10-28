"""统一的 token 估算与基线解析。

设计约定（2026-10-29 会话上下文重构）：

1. **provider 用量是权威基线**：模型响应里已经拿到真实 input tokens 时，
   上下文占用以它为基线，只对基线之后新增的消息做本地估算；
2. 本地估算统一复用 ``ESTIMATED_TOKEN_CHAR_DIVISOR = 3``（字符数 / 3，向上取整），
   并覆盖正文、reasoning 与 assistant tool call 的 ``name + JSON(input)``；
3. 本模块不读写数据库、不调用模型，纯函数，便于单测与跨入口复用。
"""
from __future__ import annotations

from typing import Any, Iterable

# 不追求与具体 provider tokenizer 一致；3 字符/token 是中文场景下的保守近似。
ESTIMATED_TOKEN_CHAR_DIVISOR = 3


def estimate_text_tokens(text: str) -> int:
    """按字符数估算 token（空文本为 0）。"""
    if not text:
        return 0
    return max(1, (len(text) + ESTIMATED_TOKEN_CHAR_DIVISOR - 1) // ESTIMATED_TOKEN_CHAR_DIVISOR)


def _content_to_text(content: Any) -> str:
    """把 LangChain / OpenAI 形态的 content 投影为可估算文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
                continue
            if not isinstance(item, dict):
                continue
            # 正文/ reasoning / 文本块都计入；图片块只按占位估算，避免漏算整块。
            item_type = str(item.get("type") or "")
            if item_type in {"text", "reasoning", "input_text"}:
                parts.append(str(item.get("text") or ""))
            elif item_type in {"image_url", "image", "input_image"}:
                parts.append("[image]")
            else:
                parts.append(str(item.get("text") or ""))
        return "\n".join(part for part in parts if part)
    return str(content)


def _tool_calls_to_text(message: Any) -> str:
    """assistant tool call 的 name + JSON(input) 也占上下文，必须计入。"""
    calls = getattr(message, "tool_calls", None)
    if not calls and isinstance(message, dict):
        calls = message.get("tool_calls")
    if not calls:
        return ""
    import json

    parts: list[str] = []
    for call in calls:
        if isinstance(call, dict):
            name = str(call.get("name") or "")
            arguments = call.get("args", call.get("input"))
        else:
            name = str(getattr(call, "name", "") or "")
            arguments = getattr(call, "args", None)
        try:
            payload = json.dumps(arguments if arguments is not None else {}, ensure_ascii=False)
        except Exception:
            payload = "{}"
        parts.append(f"{name}{payload}")
    return "".join(parts)


def estimate_message_tokens(message: Any) -> int:
    """估算单条消息的 token（文本 + reasoning + tool call）。"""
    content = message.get("content") if isinstance(message, dict) else getattr(message, "content", "")
    text = _content_to_text(content) + _tool_calls_to_text(message)
    # 每条消息固定开销（role/分隔符等）按 4 token 计，与 LangChain 惯例一致。
    return estimate_text_tokens(text) + 4


def estimate_messages_tokens(messages: Iterable[Any]) -> int:
    return sum(estimate_message_tokens(message) for message in messages)


def resolve_baseline_tokens(
    provider_input_tokens: int | None,
    messages_since_baseline: Iterable[Any] | None = None,
) -> tuple[int, str]:
    """解析当前上下文 token。

    Returns:
        (token_count, source)；source 为 ``provider_usage`` 或 ``estimate``。
    """
    if provider_input_tokens is not None and provider_input_tokens > 0:
        incremental = estimate_messages_tokens(messages_since_baseline or [])
        return provider_input_tokens + incremental, "provider_usage"
    return estimate_messages_tokens(messages_since_baseline or []), "estimate"


def char_divisor() -> int:
    """供需要复算的调用方读取统一口径（避免各自硬编码 3）。"""
    return ESTIMATED_TOKEN_CHAR_DIVISOR
