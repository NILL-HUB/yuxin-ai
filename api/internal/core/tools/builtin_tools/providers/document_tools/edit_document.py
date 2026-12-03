"""修改文件中心里的办公文档（结构化编辑，平台侧完成，结果写回为新版本）。

调用前必须先 ``read_document`` 拿到 ``base_version``（当前 upload_file_id）：
提交时做乐观锁——文件被用户/别处改过则拒绝覆盖（双快照模型：原始版本自动保留）。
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


class EditDocumentInput(BaseModel):
    """文档编辑的输入模型。"""

    entry_id: str = Field(..., description="文件中心节点 id（read_document 返回的 entry_id）")
    base_version: str = Field(
        ..., description="read_document 返回的 base_version（当前 upload_file_id），防覆盖乐观锁"
    )
    ops: list[dict[str, Any]] = Field(
        ...,
        description=(
            "编辑操作列表。xlsx：set_cell{sheet?,cell|row+col,value} / "
            "set_range{sheet?,start,values[][]} / append_row{sheet?,values[]} / "
            "add_sheet{name} / rename_sheet{sheet,new_name}；"
            "docx：replace_text{find,replace} / set_paragraph{index,text} / "
            "append_paragraph{text} / set_table_cell{table_index,row,col,text} / "
            "set_paragraph_format{index,alignment?,bold?,italic?,underline?,color?,size?}；"
            "pptx：set_slide_title{slide,text} / set_slide_bullets{slide,bullets[]} / "
            "set_shape_text{slide,shape_index,text} / add_slide{title,bullets[]?,layout?} / "
            "delete_slide{slide}；pdf：delete_page{page} / move_page{from,to} / "
            "rotate_page{page,degrees} / add_text{page,text,position:header|footer|center,size?} / "
            "replace_text{page,find,replace,color?}（视觉覆盖式改正文，原文字仍在内容流）/ "
            "add_highlight{page,x,y,width,height,color?}（PDF 坐标，左下原点）/ "
            "set_metadata{title?,author?,subject?}；文本：set_content{content} / replace{find,replace}。"
        ),
    )
    summary: str = Field("", description="可选：本次修改的一句话说明")


class EditDocumentTool(BaseTool):
    """修改文件中心办公文档并保存为新版本。"""

    name: str = "edit_document"
    description: str = (
        "修改文件中心里的办公文档并保存为新版本（原始版本自动保留一版，可恢复）。"
        "必须先 read_document 读取内容并拿到 base_version，再按格式提供 ops。"
        "支持 docx/xlsx/pptx/文本类；PDF 支持页级操作、正文文字视觉替换与高亮批注"
        "（原文字仍保留在内容流，复制/搜索可能命中旧文本）。"
        "修改成功后右侧工作台会自动打开最新版本。"
    )
    args_schema: type[BaseModel] = EditDocumentInput
    account_id: str = ""

    def _run(
        self,
        entry_id: str = "",
        base_version: str = "",
        ops: list[dict[str, Any]] | None = None,
        summary: str = "",
        **kwargs: Any,
    ) -> str:
        def _fail(message: str) -> str:
            return json.dumps({"ok": False, "error": message}, ensure_ascii=False)

        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法修改文档")
        try:
            UUID(account_id)
        except (ValueError, TypeError, AttributeError):
            return _fail(f"账号标识不可用：{account_id}")
        try:
            entry_uuid = UUID(str(entry_id or "").strip())
        except (ValueError, TypeError, AttributeError):
            return _fail("entry_id 无效（请先用 read_document 获取）")
        if not isinstance(ops, list) or not ops:
            return _fail("ops 不能为空：请提供至少一个编辑操作")

        try:
            file_center, document_edit = _load_services()
            record = file_center.read_file_bytes(account_id, entry_uuid)
            edited = document_edit.apply_edits(record["name"], record["content"], ops)
            saved = file_center.save_file_bytes(
                account_id,
                entry_uuid,
                content=edited,
                base_version=str(base_version or "").strip(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("编辑文档失败 entry_id=%s", entry_id, exc_info=True)
            return _fail(f"修改文档失败：{exc}")

        payload: dict[str, Any] = {
            "ok": True,
            "entry_id": str(entry_uuid),
            "upload_file_id": saved["upload_file_id"],
            "name": saved["name"],
            "url": saved["url"],
            "summary": str(summary or ""),
            "message": (
                f"已修改「{saved['name']}」并保存为新版本（原始版本已保留，"
                "可在右侧工作台「恢复原始版本」）"
            ),
            # 工作台声明：修改完成自动打开最新版本预览（与 video_draft / export_document 同协议）
            "workbench": {
                "type": "file",
                "url": saved["url"],
                "name": saved["name"],
                "extension": saved["extension"],
                "entry_id": str(entry_uuid),
                "upload_file_id": saved["upload_file_id"],
            },
        }
        # 产物回传约定（与 export_document 同一条链路）：前端从工具返回值里读
        # artifacts 才会在对话里给出附件卡。此前 edit_document 只有顶层 url，
        # 消息 artifacts 恒为空——用户改了文档却拿不到可下载的附件
        # （2026-12-04 产物链路审计发现，同族于 qrcode_generate 缺陷）。
        payload["artifacts"] = [
            {
                "id": saved["upload_file_id"],
                "name": saved["name"],
                "url": saved["url"],
                "extension": saved["extension"],
            }
        ]
        return json.dumps(payload, ensure_ascii=False, default=str)

    async def _arun(
        self,
        entry_id: str = "",
        base_version: str = "",
        ops: list[dict[str, Any]] | None = None,
        summary: str = "",
        **kwargs: Any,
    ) -> str:
        return self._run(
            entry_id=entry_id,
            base_version=base_version,
            ops=ops,
            summary=summary,
            **kwargs,
        )


def edit_document(**kwargs: Any) -> BaseTool:
    """工厂函数：返回文档编辑工具。"""
    return EditDocumentTool(account_id=str(kwargs.get("account_id") or "").strip())
