"""用户回收站彻底删除工具：不可恢复，立即释放云端容量。"""
from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


def _fail(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)


class PurgeRecycleBinItemInput(BaseModel):
    """彻底删除回收站条目输入。"""

    item_id: int = Field(
        ...,
        ge=1,
        description="回收站条目 id（先用 list_recycle_bin_items 查出）",
    )


class PurgeRecycleBinItemTool(BaseTool):
    """彻底删除用户回收站条目并立即释放云端容量。"""

    name: str = "purge_recycle_bin_item"
    description: str = (
        "彻底删除**平台用户回收站**中的一条待销毁条目，并立即释放它占用的云端容量。"
        "此操作不可恢复；调用前必须先向用户确认，系统也会弹出确认卡。"
        "本机文件（desktop_local）不会释放云端容量；操作系统回收站请用 os_recycle_bin。"
    )
    args_schema: type[BaseModel] = PurgeRecycleBinItemInput
    account_id: str = ""

    def _run(self, item_id: int = 0, **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法彻底删除")
        if int(item_id or 0) <= 0:
            return _fail("缺少回收站条目 id")
        try:
            from uuid import UUID

            from app.http.module import injector
            from internal.service.recycle_bin_service import RecycleBinService

            result = injector.get(RecycleBinService).purge_user_item(
                int(item_id), UUID(account_id)
            )
            released = int(result.get("released_bytes") or 0)
            return json.dumps(
                {
                    "ok": True,
                    "item_id": result.get("id"),
                    "resource_type": result.get("resource_type"),
                    "resource_name": result.get("resource_name"),
                    "released_bytes": released,
                    "message": (
                        f"已彻底删除「{result.get('resource_name') or ''}」，释放云端容量 {released} 字节"
                        if released > 0
                        else "已彻底删除；本机文件不占用云端容量"
                    ),
                },
                ensure_ascii=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "彻底删除回收站条目失败 account_id=%s item_id=%s",
                account_id,
                item_id,
                exc_info=True,
            )
            return _fail(f"彻底删除失败：{exc}")

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def purge_recycle_bin_item(**kwargs: Any) -> BaseTool:
    """工厂函数：返回彻底删除回收站工具。"""
    return PurgeRecycleBinItemTool(
        account_id=str(kwargs.get("account_id") or "").strip()
    )
