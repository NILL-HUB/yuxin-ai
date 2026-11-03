"""显式 prompt caching 断点（Anthropic 协议）。

OpenAI / DeepSeek 等按前缀自动缓存，请求侧无需标记；Anthropic 必须显式在
content block 上放 ``cache_control``，否则不会产生任何缓存命中。本模块只负责
「判断是否需要 + 打点」，不参与业务逻辑，也不是第二套缓存机制。
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import SystemMessage


def supports_explicit_prompt_cache(llm: Any) -> bool:
    """模型是否需要显式缓存断点（仅 Anthropic 协议需要）。

    运行时故障转移代理会透传底层模型属性，因此直接看 `_llm_type` 即可；不依赖
    模型池配置，避免「模型换了但配置没改」导致漏打点。
    """
    llm_type = str(getattr(llm, "_llm_type", "") or "").lower()
    if "anthropic" in llm_type or "claude" in llm_type:
        return True
    try:
        return bool(getattr(llm, "anthropic_api_url", None))
    except Exception:
        return False


def apply_cache_breakpoint(system_message: SystemMessage) -> SystemMessage:
    """给 system 消息末尾的文本块加 ephemeral 缓存断点。

    - 已经是 block 列表时，只给最后一个 text 块打点；
    - 纯字符串时包装成单个 text block；
    - 其他形状原样返回，避免破坏非 Anthropic 路径。
    """
    content = system_message.content
    if isinstance(content, str):
        if not content:
            return system_message
        return SystemMessage(
            content=[
                {
                    "type": "text",
                    "text": content,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        )

    if isinstance(content, list) and content:
        blocks = [dict(block) if isinstance(block, dict) else block for block in content]
        for index in range(len(blocks) - 1, -1, -1):
            block = blocks[index]
            if isinstance(block, dict) and block.get("type") == "text":
                block["cache_control"] = {"type": "ephemeral"}
                break
        return SystemMessage(content=blocks)

    return system_message
