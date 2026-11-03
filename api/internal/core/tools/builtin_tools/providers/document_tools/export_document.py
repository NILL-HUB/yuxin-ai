"""文档导出工具（对话内导出 Word / Excel / PPT / PDF）。

小钰在对话里把内容导出为可下载文档：渲染在**平台侧**完成（无需用户在电脑上装任何依赖），
产物直接进用户文件中心「产物/」并在对话中给出可下载卡片。

历史缺陷（用户实测）：用户说「导出成 Word 文档」时 Agent 只能走 `os_terminal`，在用户电脑上
`pip install python-docx` 再跑脚本——触发高危审批、依赖用户机器环境、失败率高。

account 获取方式与 `create_knowledge_base` / `render_video` 一致——由运行时挂载点通过工厂参数
`account_id` 注入当前账号。
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from internal.service.document_export_service import FORMAT_ALIASES, FORMAT_LABELS

logger = logging.getLogger(__name__)

def _load_document_export_service():
    from app.http.module import injector
    from internal.service.document_export_service import DocumentExportService

    return injector.get(DocumentExportService)


class ExportDocumentInput(BaseModel):
    """文档导出的输入模型。"""

    title: str = Field(..., description="文档标题，例如「2026 年 Q1 季度报告」")
    content: str = Field(
        ...,
        description=(
            "文档正文，使用 Markdown 表达结构：`#`/`##` 标题层级、`-` 列表、"
            "`| a | b |` 表格、``` 代码块、`**加粗**` 等。导出 Excel 时必须含 Markdown 表格；"
            "导出 PPT 时用 `##` 作为每页标题、其下条目作为要点"
        ),
    )
    format: str = Field(
        "docx",
        description="导出格式：docx（Word）/ xlsx（Excel）/ pptx（PPT）/ pdf，默认 docx",
    )
    filename: str = Field("", description="可选文件名（不含扩展名），默认取文档标题")


class ExportDocumentTool(BaseTool):
    """在对话内把内容导出为文档并存入用户文件中心。"""

    name: str = "export_document"
    description: str = (
        "当用户要求「导出成 Word/Excel/PPT/PDF」「生成一份文档/报告/表格/演示文稿」"
        "「把上面的内容整理成文档」时调用。渲染在平台侧完成，无需用户电脑安装任何依赖；"
        "导出成功后文档会存入用户文件中心「产物/」并在对话中给出下载入口。已有文档转格式时，先用 read_document 取正文，再用本工具目标格式导出；不要在沙箱安装 LibreOffice/python-docx。"
    )
    args_schema: type[BaseModel] = ExportDocumentInput
    account_id: str = ""

    def _run(
        self,
        title: str = "",
        content: str = "",
        format: str = "docx",
        filename: str = "",
        **kwargs: Any,
    ) -> str:
        def _fail(message: str) -> str:
            return json.dumps({"ok": False, "error": message}, ensure_ascii=False)

        normalized_title = str(title or "").strip()
        normalized_content = str(content or "").strip()
        if not normalized_content:
            return _fail("缺少文档正文（content）")

        # 格式归一由服务层唯一权威处理（含 word/excel/ppt 等别名）；此处只做前置提示
        requested_format = str(format or "docx").strip().lower().lstrip(".")
        if requested_format not in FORMAT_ALIASES:
            return _fail(
                f"不支持的导出格式：{format or '（空）'}，可选：docx / xlsx / pptx / pdf"
            )

        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法导出文档")
        try:
            UUID(account_id)
        except (ValueError, TypeError, AttributeError):
            return _fail(f"账号标识不可用：{account_id}")

        # 规范格式（用于标签与扩展名回传）：别名归一以服务层的表为唯一权威
        result_format = FORMAT_ALIASES.get(requested_format, "docx")
        try:
            service = _load_document_export_service()
            result = service.export(
                account_id,
                title=normalized_title,
                content=normalized_content,
                fmt=requested_format,
                filename=str(filename or "").strip(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("导出文档失败 account_id=%s format=%s", account_id, requested_format, exc_info=True)
            return _fail(f"导出文档失败：{exc}")

        if not result.ok:
            return _fail(result.error)

        payload: dict[str, Any] = {
            "ok": True,
            "file_id": result.file_id,
            "name": result.name,
            "size": result.size,
            # 不把签名 URL 放在顶层：模型会把顶层 url 原文抄进回答（含 q-ak/签名）。
            # 下载地址只放 artifacts/workbench，由附件卡与工作台消费。
            "folder": result.folder,
            "format": FORMAT_LABELS[result_format],
            "message": (
                f"已生成 {FORMAT_LABELS[result_format]}「{result.name}」并存入你的"
                f"文件中心「{result.folder}/」，可在对话中直接下载。"
            ),
        }
        # 工作台声明：产物生成后前端自动打开右侧「文件」作业面预览（与 video_draft
        # 同一协议）——用户在对话里直接看到成品，不必先去找下载卡片
        if result.url:
            workbench = {
                "type": "file",
                "url": result.url,
                "name": result.name,
                "extension": result_format,
                # base_version = 当前上传版本；工作台保存编辑时据此做乐观锁
                "upload_file_id": result.file_id,
            }
            if result.entry_id:
                workbench["entry_id"] = result.entry_id
            payload["workbench"] = workbench
        # 产物回传约定：前端从工具返回值里读 artifacts（与视频渲染/沙箱产物同一链路）
        payload["artifacts"] = [
            {
                "id": result.file_id,
                "name": result.name,
                "url": result.url,
                "size": result.size,
                "mime_type": "",
                "extension": result_format,
            }
        ]
        return json.dumps(payload, ensure_ascii=False)


def export_document(**kwargs: Any) -> BaseTool:
    """工厂函数：返回文档导出工具。"""
    return ExportDocumentTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
    )
