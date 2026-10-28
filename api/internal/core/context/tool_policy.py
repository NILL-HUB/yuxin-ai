"""工具结果生命周期：分档、折行与 artifact 化。

进入 Agent state 之前处理，避免「本轮工具循环」把上下文撑爆：

- < 1.5k tokens：原文；
- 1.5k–12k：结构化压缩（复用 context_compression）；
- > 12k：全文落 ``context_artifact``，prompt 只留摘要 + artifact_id。
"""
from __future__ import annotations

import logging
from typing import Any

from internal.core.memory.token_estimate import estimate_text_tokens

logger = logging.getLogger(__name__)

RAW_MAX_TOKENS = 1_500
ARTIFACT_THRESHOLD_TOKENS = 12_000
SUMMARY_HEAD_CHARS = 800
SUMMARY_TAIL_CHARS = 200


def classify_tool_result(content: str) -> str:
    tokens = estimate_text_tokens(content)
    if tokens <= RAW_MAX_TOKENS:
        return "raw"
    if tokens <= ARTIFACT_THRESHOLD_TOKENS:
        return "compressed"
    return "artifact"


def _externalize_text(
    content: str,
    *,
    conversation_id: Any,
    message_id: Any,
    tool_call_id: str,
    tool_name: str,
) -> str | None:
    """写入 artifact 表，返回占位内容；失败返回 None（保持原文）。"""
    try:
        from internal.extension.database_extension import db
        from internal.service.context_artifact_service import ContextArtifactService

        artifact = ContextArtifactService(db=db).store(
            conversation_id=conversation_id,
            message_id=message_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            content=content,
        )
        head = content[:SUMMARY_HEAD_CHARS].replace("\n", " ")
        tail = content[-SUMMARY_TAIL_CHARS:].replace("\n", " ") if len(content) > SUMMARY_TAIL_CHARS else ""
        return (
            f"[工具结果过大，已存为 artifact]\n"
            f"tool={tool_name or 'unknown'} artifact_id={artifact.id} "
            f"original_chars={len(content)}\n"
            f"摘要（首尾）：{head}" + (f" … {tail}" if tail else "") + "\n"
            f"需要完整内容时调用 read_artifact(artifact_id=\"{artifact.id}\", offset=0, limit=4000) 分页读取。"
        )
    except Exception:
        logger.warning("工具结果 artifact 化失败，保留原文", exc_info=True)
        return None


def apply_tool_result_policy(
    messages: list[Any],
    *,
    conversation_id: Any = None,
    message_id: Any = None,
) -> list[Any]:
    """对 ToolMessage 做分档处理；返回新列表，失败原样返回。"""
    if not messages or conversation_id is None:
        return messages
    try:
        from langchain_core.messages import ToolMessage

        from internal.core.context_compression import compress_content
    except Exception:
        return messages

    updated = list(messages)
    for index, message in enumerate(messages):
        if not isinstance(message, ToolMessage):
            continue
        content = message.content
        if not isinstance(content, str) or not content.strip():
            continue
        kind = classify_tool_result(content)
        if kind == "raw":
            continue
        if kind == "compressed":
            try:
                result = compress_content(content, tool_name=getattr(message, "name", "") or "")
                if result.was_compressed and result.compressed_content != content:
                    updated[index] = message.model_copy(
                        update={"content": result.compressed_content}
                    )
            except Exception:
                logger.debug("工具结果结构压缩失败，保留原文", exc_info=True)
            continue
        externalized = _externalize_text(
            content,
            conversation_id=conversation_id,
            message_id=message_id,
            tool_call_id=str(getattr(message, "tool_call_id", "") or ""),
            tool_name=str(getattr(message, "name", "") or ""),
        )
        if externalized:
            updated[index] = message.model_copy(update={"content": externalized})
    return updated
