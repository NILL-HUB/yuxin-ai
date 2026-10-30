"""浏览器会话只读视图服务（右侧工作台用）。

职责边界：
- **不新建浏览器会话**：只读取 `browser_action` 已经打开的会话画面；没有会话就
  明确返回 no_session，避免用户点开工作台就凭空启动一个 Chromium。
- **归属校验单一入口**：只允许访问自己名下会话（conversation.created_by）。
  工作台是会话作用域的通用容器，浏览器画面同样按会话隔离，不能跨会话窥屏。
- 与 `browser_action` 共用 `call_host_worker`（桌面 bridge / 静态 worker 两条路径），
  不另写一套 worker 调用逻辑。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from injector import inject

from internal.exception import NotFoundException
from internal.model.conversation import Conversation
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService


@inject
@dataclass
class BrowserSessionService(BaseService):
    db: SQLAlchemy

    def _assert_owned(self, account_id, session_id: str) -> Conversation:
        """会话归属校验：session_id 即 conversation_id（与 browser_action 同键）。"""
        try:
            conversation_id = UUID(str(session_id))
        except (TypeError, ValueError):
            raise NotFoundException("浏览器会话不存在或无权访问")
        conversation = (
            self.db.session.query(Conversation)
            .filter(
                Conversation.id == conversation_id,
                Conversation.created_by == account_id,
                Conversation.is_deleted.is_(False),
            )
            .one_or_none()
        )
        if conversation is None:
            raise NotFoundException("浏览器会话不存在或无权访问")
        return conversation

    def read_snapshot(
        self, *, account_id, session_id: str, device_id: str = ""
    ) -> dict[str, Any]:
        conversation = self._assert_owned(account_id, session_id)
        payload = {
            "action": "screenshot",
            "session_id": str(session_id),
            "requester": str(account_id),
            "device_id": str(device_id or conversation.desktop_device_id or ""),
            "timeout": 15000,
        }
        result = self._call_worker(payload)
        if not result.get("ok"):
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": str(result.get("error") or "浏览器会话不可用"),
                "error_code": str(result.get("error_code") or "browser_unavailable"),
            }
        return {
            "ok": True,
            "session_id": str(session_id),
            "url": str(result.get("url") or ""),
            "title": str(result.get("title") or ""),
            "image_data_url": str(result.get("image_data_url") or ""),
            "width": int(result.get("width") or 1280),
            "height": int(result.get("height") or 800),
        }

    def close_session(
        self, *, account_id, session_id: str, device_id: str = ""
    ) -> dict[str, Any]:
        conversation = self._assert_owned(account_id, session_id)
        payload = {
            "action": "close",
            "session_id": str(session_id),
            "requester": str(account_id),
            "device_id": str(device_id or conversation.desktop_device_id or ""),
            "timeout": 10000,
        }
        result = self._call_worker(payload)
        return {
            "ok": bool(result.get("ok")),
            "session_id": str(session_id),
            "error": str(result.get("error") or ""),
        }

    @staticmethod
    def _call_worker(payload: dict[str, Any]) -> dict[str, Any]:
        from internal.core.tools.builtin_tools.providers.worker_client import (
            call_host_worker,
        )

        return call_host_worker(
            payload,
            purpose="/browser",
            error_prefix="读取浏览器画面失败",
            static_url_env="BROWSER_AUTOMATION_URL",
            static_token_env="BROWSER_AUTOMATION_TOKEN",
            unavailable_error=(
                "未找到可用的浏览器自动化连接（当前账号未注册在线设备），"
                "且 BROWSER_AUTOMATION_URL/TOKEN 未配置，浏览器自动化默认关闭"
            ),
            timeout=20,
        )
