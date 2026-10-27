"""用户回收站查询工具：列出待销毁/已恢复/已销毁条目。"""
from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


def _fail(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)


class ListRecycleBinItemsInput(BaseModel):
    """用户回收站列表输入。"""

    resource_type: str = Field("", description="可选：按资源类型过滤（knowledge_base / knowledge_document / upload_file 等）")
    status: str = Field("pending", description="状态：pending 待销毁（默认）/ restored 已恢复 / expired 已销毁；空串=全部")
    page: int = Field(1, ge=1, description="页码")
    page_size: int = Field(20, ge=1, le=50, description="每页条数")


class ListRecycleBinItemsTool(BaseTool):
    """列出当前用户回收站条目，供彻底删除前确认 item_id。"""

    name: str = "list_recycle_bin_items"
    description: str = (
        "查看**平台用户回收站**（知识库、文件中心文件、定时任务、记忆等），返回条目 id、名称、"
        "类型、状态、到期时间与占用字节，以及账号回收站总占用/上限。用户说「回收站里有什么」"
        "「删除的文件还在占空间」「还有多少容量可释放」时先用本工具；要彻底删除并释放云端容量，"
        "再用 purge_recycle_bin_item（会要求用户确认）。"
        "注意：本机操作系统回收站请用 os_recycle_bin，不要混淆。"
    )
    args_schema: type[BaseModel] = ListRecycleBinItemsInput
    account_id: str = ""

    def _run(
        self,
        resource_type: str = "",
        status: str = "pending",
        page: int = 1,
        page_size: int = 20,
        **kwargs: Any,
    ) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法查看回收站")
        try:
            from uuid import UUID

            from app.http.module import injector
            from internal.service.recycle_bin_service import RecycleBinService

            service = injector.get(RecycleBinService)
            account_uuid = UUID(account_id)
            result = service.list_user_items(
                account_id=account_uuid,
                page=int(page or 1),
                page_size=int(page_size or 20),
                resource_type=str(resource_type or "").strip() or None,
                status=str(status or "").strip() or None,
            )
            usage = service.user_recycle_usage(account_uuid)
            items = []
            for item in result.get("items") or []:
                expire_at = getattr(item, "expire_at", None)
                items.append(
                    {
                        "item_id": item.id,
                        "resource_type": item.resource_type,
                        "resource_name": item.resource_name,
                        "size_bytes": int(getattr(item, "size_bytes", 0) or 0),
                        "status": item.status,
                        "deleted_by_type": item.deleted_by_type,
                        "deleted_at": item.deleted_at.isoformat() if getattr(item, "deleted_at", None) else "",
                        "expire_at": expire_at.isoformat() if expire_at else "",
                    }
                )
            return json.dumps(
                {
                    "ok": True,
                    "total": int(result.get("total") or 0),
                    "usage": usage,
                    "items": items,
                },
                ensure_ascii=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询用户回收站失败 account_id=%s", account_id, exc_info=True)
            return _fail(f"查询回收站失败：{exc}")


def list_recycle_bin_items(**kwargs: Any) -> BaseTool:
    """工厂函数：返回用户回收站查询工具。"""
    return ListRecycleBinItemsTool(
        account_id=str(kwargs.get("account_id") or "").strip()
    )
