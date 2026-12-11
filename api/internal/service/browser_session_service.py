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
        self,
        *,
        account_id,
        session_id: str,
        device_id: str = "",
        tab: str = "",
    ) -> dict[str, Any]:
        conversation = self._assert_owned(account_id, session_id)
        payload = {
            "action": "screenshot",
            "session_id": str(session_id),
            "tab": str(tab or ""),
            "requester": str(account_id),
            "device_id": str(device_id or conversation.desktop_device_id or ""),
            "timeout": 15000,
        }
        # 工作区优先：与 browser_action 的通道解析顺序保持一致。否则 agent 在
        # 容器里执行、工作台去 P0 截图，用户看到的是另一个浏览器的画面
        # （2026-12-11 缺陷）。
        workspace = self._call_workspace_browser(account_id, payload)
        if workspace is not None:
            return self._workspace_snapshot_result(session_id, workspace)
        result = self._call_worker_for_conversation(conversation, payload)
        if not result.get("ok"):
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": str(result.get("error") or "浏览器会话不可用"),
                "error_code": str(result.get("error_code") or "browser_unavailable"),
                "channel": "host",
            }
        return {
            "ok": True,
            "session_id": str(session_id),
            "url": str(result.get("url") or ""),
            "title": str(result.get("title") or ""),
            "image_data_url": str(result.get("image_data_url") or ""),
            "width": int(result.get("width") or 1280),
            "height": int(result.get("height") or 800),
            "channel": "host",
            "policy": result.get("policy") or {},
            "tab": str(result.get("tab") or tab or "default"),
            "tabs": result.get("tabs") or [],
        }

    @staticmethod
    def _call_workspace_browser(
        account_id, payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        """走工作区桥；不可用（无工作区/冷却/桥失败）返回 None 由调用方降级。"""
        from internal.service import workspace_browser_client

        return workspace_browser_client.call(account_id, payload)

    @staticmethod
    def _workspace_snapshot_result(
        session_id: str, result: dict[str, Any]
    ) -> dict[str, Any]:
        """把工作区桥的 screenshot_b64 统一成前端使用的 image_data_url。"""
        if not result.get("ok"):
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": str(result.get("error") or "浏览器会话不可用"),
                "error_code": str(result.get("error_code") or "browser_unavailable"),
                "channel": "workspace",
            }
        encoded = str(result.get("screenshot_b64") or "")
        return {
            "ok": True,
            "session_id": str(session_id),
            "url": str(result.get("url") or ""),
            "title": str(result.get("title") or ""),
            "image_data_url": (
                f"data:image/png;base64,{encoded}" if encoded else ""
            ),
            "width": int(result.get("width") or 1280),
            "height": int(result.get("height") or 800),
            "channel": "workspace",
            "policy": result.get("policy") or {},
            "tab": str(result.get("tab") or "default"),
            "tabs": result.get("tabs") or [],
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
        x: float | None = None,
        y: float | None = None,
        key: str = "",
        tab: str = "",
    ) -> dict[str, Any]:
        """工作台手动操作（导航/后退/刷新/点击/输入/按键/滚动/坐标点击）。

        与 Agent 的 browser_action 共用同一个 worker 会话；只允许会话所有者操作，
        不新建第二套浏览器执行链。手动操作不经过 Agent 审批（用户本人在操作自己的
        浏览器），但仍受会话归属校验。

        坐标点击/键盘输入（click_xy/type_text/press_key）只在这里开放：
        验证码/登录页需要用户在画面上直接操作，agent 的 selector 定位覆盖不了。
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
            "click_xy",
            "type_text",
            "press_key",
            "tabs",
            "close_tab",
        }
        if normalized_action == "reload":
            snapshot = self.read_snapshot(
                account_id=account_id,
                session_id=session_id,
                device_id=device_id,
                tab=tab,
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
        if normalized_action == "click_xy":
            if x is None or y is None:
                return {
                    "ok": False,
                    "session_id": str(session_id),
                    "error": "坐标点击需要 x/y 数值",
                }
            try:
                x = float(x)
                y = float(y)
            except (TypeError, ValueError):
                return {
                    "ok": False,
                    "session_id": str(session_id),
                    "error": "坐标点击需要合法的 x/y 数值",
                }
        if normalized_action == "type_text" and not text:
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": "键盘输入需要 text",
            }
        if normalized_action == "press_key" and not (key or text):
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": "按键操作需要按键名",
            }
        if normalized_action == "close_tab" and not tab:
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": "关闭标签需要 tab",
            }

        payload = {
            "action": normalized_action,
            "session_id": str(session_id),
            "tab": str(tab or ""),
            "requester": str(account_id),
            "device_id": str(device_id or conversation.desktop_device_id or ""),
            "url": str(url or ""),
            "selector": str(selector or ""),
            "text": str(text or ""),
            "key": str(key or text or ""),
            "wait_ms": max(0, int(wait_ms or 0)),
            "timeout": 30000,
            "x": x,
            "y": y,
        }
        # 通道顺序与 browser_action 一致：工作区优先，不可用才降级 P0/桌面。
        workspace = self._call_workspace_browser(account_id, payload)
        if workspace is not None:
            workspace.pop("screenshot_b64", None)
            workspace.pop("image_base64", None)
            workspace.pop("image_data_url", None)
            workspace["channel"] = "workspace"
            return workspace
        result = self._call_worker_for_conversation(conversation, payload, timeout=60)
        # 截图类返回也可能带 base64；这里只返回操作结果，下一轮 read_snapshot 取画面。
        if isinstance(result, dict):
            result.pop("image_base64", None)
            result.pop("image_data_url", None)
            result["channel"] = "host"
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
        workspace = self._call_workspace_browser(account_id, payload)
        if workspace is not None:
            return {
                "ok": bool(workspace.get("ok")),
                "session_id": str(session_id),
                "error": str(workspace.get("error") or ""),
                "channel": "workspace",
            }
        result = self._call_worker_for_conversation(conversation, payload)
        return {
            "ok": bool(result.get("ok")),
            "session_id": str(session_id),
            "error": str(result.get("error") or ""),
            "channel": "host",
        }

    def get_handoff(self, *, account_id, session_id: str) -> dict[str, Any]:
        """当前会话是否在等待用户完成页面操作（handoff）。

        数据源是 `tool_confirmation` 里 pending 的 browser_action 确认：
        handoff 复用既有确认/等待框架，不新建第二套状态机。
        """
        self._assert_owned(account_id, session_id)
        row = self._pending_handoff(account_id, session_id)
        if row is None:
            return {
                "ok": True,
                "active": False,
                "session_id": str(session_id),
            }
        tool_input = row.tool_input if isinstance(row.tool_input, dict) else {}
        return {
            "ok": True,
            "active": True,
            "session_id": str(session_id),
            "confirmation_id": str(row.id),
            "reason": str(row.reason or ""),
            "url": str(tool_input.get("url") or ""),
        }

    def continue_handoff(self, *, account_id, session_id: str) -> dict[str, Any]:
        """用户在工作台点「继续」：把 pending 的确认置为 confirmed。

        Agent 侧正在 `_wait_for_confirmation` 阻塞等待；确认后同一轮继续。
        重复点击幂等（已 confirmed 直接返回状态）。
        """
        self._assert_owned(account_id, session_id)
        row = self._pending_handoff(account_id, session_id)
        if row is None:
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": "当前没有等待继续的浏览器操作",
                "error_code": "no_handoff",
            }
        try:
            from internal.model.account import Account

            account = (
                self.db.session.query(Account)
                .filter(Account.id == UUID(str(account_id)))
                .one_or_none()
            )
        except Exception:
            account = None
        if account is None:
            return {
                "ok": False,
                "session_id": str(session_id),
                "error": "账号不存在或已失效",
                "error_code": "account_not_found",
            }
        from internal.service.tool_confirmation_service import (
            ToolConfirmationService,
        )

        confirmation = ToolConfirmationService(db=self.db).confirm(
            str(row.id), account
        )
        return {
            "ok": True,
            "session_id": str(session_id),
            "confirmation_id": str(row.id),
            "status": str(confirmation.status or ""),
        }

    def _pending_handoff(self, account_id, session_id: str):
        """查该会话 pending 的 browser_action 确认（最新一条）。"""
        from internal.model.tool_confirmation import ToolConfirmation

        try:
            conversation_id = UUID(str(session_id))
            owner_id = UUID(str(account_id))
        except (TypeError, ValueError):
            return None
        try:
            return (
                self.db.session.query(ToolConfirmation)
                .filter(
                    ToolConfirmation.owner_account_id == owner_id,
                    ToolConfirmation.conversation_id == conversation_id,
                    ToolConfirmation.tool_name == "browser_action",
                    ToolConfirmation.status == "pending",
                )
                .order_by(ToolConfirmation.created_at.desc())
                .first()
            )
        except Exception:
            return None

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
