"""读取文件中心办公文档的结构化内容（docx / xlsx / pptx / 文本）。

小钰修改文件前先读结构：拿到段落/单元格/幻灯片文本 + ``base_version``（当前
upload_file_id），``edit_document`` 用它做乐观锁。PDF 不支持结构化读取。
"""
from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


def _load_services():
    from app.http.module import injector
    from internal.service.document_edit_service import DocumentEditService
    from internal.service.file_center_service import FileCenterService

    return injector.get(FileCenterService), injector.get(DocumentEditService)


class ReadDocumentInput(BaseModel):
    """文档读取的输入模型。"""

    entry_id: str = Field(
        ..., description="文件中心节点 id（先用 file_center 的 list 操作获取）"
    )


class ReadDocumentTool(BaseTool):
    """读取文件中心办公文档的结构化内容。"""

    name: str = "read_document"
    description: str = (
        "读取文件中心里办公文档的结构化内容：docx（段落与格式：对齐/粗体/斜体/下划线/"
        "颜色/字号，及表格）、xlsx（工作表与单元格，公式保留）、pptx（每页标题与正文文本）、"
        "pdf（页数/每页尺寸与文本摘要）、文本类。返回内容、文件名、extension 与 "
        "base_version（当前版本）；要修改请把 base_version 原样传给 edit_document。"
    )
    args_schema: type[BaseModel] = ReadDocumentInput
    account_id: str = ""

    def _run(self, entry_id: str = "", **kwargs: Any) -> str:
        def _fail(message: str) -> str:
            return json.dumps({"ok": False, "error": message}, ensure_ascii=False)

        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法读取文档")
        try:
            UUID(account_id)
        except (ValueError, TypeError, AttributeError):
            return _fail(f"账号标识不可用：{account_id}")
        try:
            entry_uuid = UUID(str(entry_id or "").strip())
        except (ValueError, TypeError, AttributeError):
            return _fail("entry_id 无效（请先用 file_center 的 list 操作获取）")

        try:
            file_center, document_edit = _load_services()
            record = file_center.read_file_bytes(account_id, entry_uuid)
            structure = document_edit.read_structure(record["name"], record["content"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取文档结构失败 entry_id=%s", entry_id, exc_info=True)
            return _fail(f"读取文档失败：{exc}")

        return json.dumps(
            {
                "ok": True,
                "entry_id": str(entry_uuid),
                "name": record["name"],
                "extension": record["extension"],
                "base_version": record["upload_file_id"],
                "structure": structure,
            },
            ensure_ascii=False,
            default=str,
        )

    async def _arun(self, entry_id: str = "", **kwargs: Any) -> str:
        return self._run(entry_id=entry_id, **kwargs)


def read_document(**kwargs: Any) -> BaseTool:
    """工厂函数：返回文档读取工具。"""
    return ReadDocumentTool(account_id=str(kwargs.get("account_id") or "").strip())
