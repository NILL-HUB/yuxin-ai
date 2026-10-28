"""``read_artifact`` 元工具：分页回读被 artifact 化的工具结果全文。"""
from __future__ import annotations

import logging
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

READ_ARTIFACT_NAME = "read_artifact"


class _ReadArtifactArgs(BaseModel):
    artifact_id: str = Field(description="artifact 标识（工具结果占位内容里给出的 artifact_id）")
    offset: int = Field(default=0, description="字符偏移，从 0 开始")
    limit: int = Field(default=4000, description="本次读取的最大字符数（上限 20000）")


def build_read_artifact_tool(conversation_id: Any) -> StructuredTool:
    """构造绑定当前会话的 ``read_artifact`` 工具（跨会话不可读）。"""

    def _run(artifact_id: str, offset: int = 0, limit: int = 4000) -> str:
        try:
            from uuid import UUID

            from internal.extension.database_extension import db
            from internal.service.context_artifact_service import (
                ContextArtifactService,
            )

            parsed = UUID(str(artifact_id))
            result = ContextArtifactService(db=db).read(
                parsed,
                conversation_id=conversation_id,
                offset=offset,
                limit=limit,
            )
            if result is None:
                return "未找到该 artifact，或它不属于当前会话。"
            header = (
                f"artifact_id={result['artifact_id']} tool={result['tool_name']} "
                f"total_chars={result['total_chars']} offset={result['offset']} "
                f"limit={result['limit']} truncated={result['truncated']}\n"
            )
            return header + result["content"]
        except Exception:
            logger.warning("read_artifact 读取失败", exc_info=True)
            return "读取 artifact 失败，请检查 artifact_id 是否正确。"

    return StructuredTool.from_function(
        func=_run,
        name=READ_ARTIFACT_NAME,
        description=(
            "分页读取被压缩为 artifact 的旧工具结果全文。当工具结果占位内容提示"
            "「已存为 artifact」且你需要完整内容时调用；按 offset/limit 分页，"
            "不要一次读取超大范围。"
        ),
        args_schema=_ReadArtifactArgs,
    )
