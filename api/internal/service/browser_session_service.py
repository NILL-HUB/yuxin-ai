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

    def _call_worker_for_conversation(
        self,
        conversation: Conversation,
        payload: dict[str, Any],
        *,
        timeout: int = 20,
    ) -> dict[str, Any]:
        """按会话执行目标调用 worker：云端会话不得隐式解析到某台设备。

        工作台直调不在 Agent 工具循环里，默认没有 execution_target_context；
        若不显式注入，``resolve_desktop_bridge`` 会走 legacy「默认设备」回退，
        把云端会话的手动操作发到用户某台电脑上。这里以会话为唯一事实源注入目标。
        """
        from internal.core.agent.execution_target_context import (
            reset_execution_target,
            set_execution_target,
        )
        from internal.entity.execution_target_entity import ExecutionTarget

        token = set_execution_target(ExecutionTarget.from_conversation(conversation))
        try:
            return self._call_worker(payload, timeout=timeout)
        finally:
            reset_execution_target(token)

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
        result = self._call_worker_for_conversation(conversation, payload)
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

    def execute_action(
        self,
        *,
        account_id,
        session_id: str,
        device_id: str = "",
        action: str,
        url: str = "",
        selector: str = "",
        text: str = "",
        wait_ms: int = 0,
    ) -> dict[str, Any]:
        """工作台手动操作（导航/后退/刷新/点击/输入/按键/滚动）。

        与 Agent 的 browser_action 共用同一个 worker 会话；只允许会话所有者操作，
        不新建第二套浏览器执行链。手动操作不经过 Agent 审批（用户本人在操作自己的
        浏览器），但仍受会话归属校验。
        """
        conversation = self._assert_owned(account_id, session_id)
        normalized_action = str(action or "").strip().lower()
        allowed = {
            "navigate",
            "back",
            "click",
            "type",
            "press",
            "scroll",
            "wait",
        }
        if normalized_action == "reload":
            snapshot = self.read_snapshot(
                account_id=account_id,
                session_id=session_id,
                device_id=device_id,
            )
            url = str(snapshot.get("url") or "").strip()
            normalized_action = "navigate"
            if not url:
                return {
                    "ok": False,
                    "session_id": str(session_id),
                    "error": "当前浏览器还没有可刷新的页面",
                }
        if normalized_action not in allowed:
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": f"不支持的手动操作：{normalized_action or '(empty)'}",
            }
        if normalized_action == "navigate":
            if not url.lower().startswith(("http://", "https://")):
                return {
                    "ok": False,
                    "session_id": str(session_id),
                    "error": "只支持 http/https 网址",
                }
        if normalized_action in {"click", "type", "scroll"} and not selector:
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": "该操作需要页面元素 selector",
            }

        payload = {
            "action": normalized_action,
            "session_id": str(session_id),
            "requester": str(account_id),
            "device_id": str(device_id or conversation.desktop_device_id or ""),
            "url": str(url or ""),
            "selector": str(selector or ""),
            "text": str(text or ""),
            "wait_ms": max(0, int(wait_ms or 0)),
            "timeout": 30000,
        }
        result = self._call_worker_for_conversation(conversation, payload, timeout=60)
        # 截图类返回也可能带 base64；这里只返回操作结果，下一轮 read_snapshot 取画面。
        if isinstance(result, dict):
            result.pop("image_base64", None)
            result.pop("image_data_url", None)
        return (
            result
            if isinstance(result, dict)
            else {"ok": False, "session_id": str(session_id), "error": str(result)}
        )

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
        result = self._call_worker_for_conversation(conversation, payload)
        return {
            "ok": bool(result.get("ok")),
            "session_id": str(session_id),
            "error": str(result.get("error") or ""),
        }

    @staticmethod
    def _call_worker(
        payload: dict[str, Any], *, timeout: int = 20
    ) -> dict[str, Any]:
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
            timeout=timeout,
        )
