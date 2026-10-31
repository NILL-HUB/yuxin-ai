"""浏览器自动化工具。

通过外部 browser automation worker（Playwright）执行受限的浏览器操作。
平台侧默认关闭：未配置 BROWSER_AUTOMATION_URL / BROWSER_AUTOMATION_TOKEN 时
返回明确错误，不会执行任何浏览器动作。风险按动作分档：navigate/snapshot 等
只读观察免确认；click/type/press 等会改变页面或提交数据的动作按 medium 风险
做一次轮内确认（管理端可强制升级为 high）。

会话与取消（2026-10-30）：
- 平台会话 id（conversation_id）随每次调用传给 worker，worker 据此复用同一个
  浏览器页面。历史实现每次动作都新建浏览器，navigate 后的 type 必然在空白页
  上等 30 秒超时（用户实测的 ``Page.fill: Timeout 30000ms exceeded``）。
- 用户点「停止」时，执行器把 CancelToken 绑到本工具；本工具在独立看门狗线程里
  轮询令牌，命中后立即向 worker 发 ``cancel``（关闭页面），正在执行的 Playwright
  动作会立刻以 Target closed 结束，而不是继续跑满超时。

定位工作流（参考 ZCode control-browser）：
- ``navigate`` / ``snapshot`` 的结果包含 ``elements``（可见输入框/按钮/链接及建议
  选择器）。模型应先 snapshot 再按页面事实选择 selector；失败时 worker 也会回传
  ``elements``，不要重复同一个选择器。
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import annotate_desktop_unavailable, call_host_worker


logger = logging.getLogger(__name__)


class BrowserActionInput(BaseModel):
    """浏览器操作输入。"""

    action: Literal[
        "navigate",
        "snapshot",
        "click",
        "type",
        "scroll",
        "back",
        "press",
        "get_images",
        "console",
        "screenshot",
    ] = Field(
        "navigate",
        description=(
            "浏览器操作：navigate=打开页面，snapshot=读取页面文本与可交互元素"
            "（含建议选择器），click=点击元素，type=填充输入，scroll=滚动到元素，"
            "back=返回，press=按键（Enter/Escape 等），get_images=列出页面图片，"
            "console=读取页面控制台日志，screenshot=截取当前页面"
        ),
    )
    url: str = Field(
        "",
        description="目标 URL（仅 http/https）；navigate/snapshot/console 必填",
    )
    selector: str = Field(
        "",
        description=(
            "元素定位：优先使用 snapshot 返回的 selector（如 #email、"
            "input[type=\"email\"]、role=button[name=\"登录\"]、placeholder=邮箱）；"
            "click/type/scroll 必填，press 可选"
        ),
    )
    text: str = Field(
        "",
        description="type 操作要填入的文本，或 press 操作的按键名（如 Enter/Escape/ArrowDown）",
    )
    wait_ms: int = Field(
        0,
        ge=0,
        le=60000,
        description="操作后等待毫秒数，默认 0",
    )
    timeout: int = Field(
        30000,
        ge=1000,
        le=120000,
        description="浏览器操作超时毫秒数，默认 30000（locator 等待内部上限 10s）",
    )


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _call_worker(payload: dict[str, Any], *, timeout: int | None = None) -> dict[str, Any]:
    # urllib 超时 = 页面动作超时(ms) + 30s 缓冲，避免动作未完成即被客户端掐断
    effective_timeout = timeout or ((int(payload.get("timeout") or 30000) // 1000) + 30)
    return call_host_worker(
        payload,
        purpose="/browser",
        error_prefix="调用浏览器自动化失败",
        static_url_env="BROWSER_AUTOMATION_URL",
        static_token_env="BROWSER_AUTOMATION_TOKEN",
        unavailable_error=(
            "未找到可用的浏览器自动化连接（当前账号未注册在线设备），"
            "且 BROWSER_AUTOMATION_URL/TOKEN 未配置，浏览器自动化默认关闭"
        ),
        timeout=effective_timeout,
    )


class BrowserActionTool(BaseTool):
    """在受控浏览器环境中执行网页操作。"""

    name: str = "browser_action"
    description: str = (
        "在受控浏览器中打开网页、读取页面内容与可交互元素、点击、填写表单、滚动、"
        "返回、按键、列出图片、读取控制台日志或截图。用于需要动态渲染、登录后页面、"
        "表单操作的网页任务。同一会话内会复用同一个浏览器页面：先 navigate/snapshot "
        "读取页面事实，再用返回的 selector 操作；操作失败时重新 snapshot，不要重复"
        "同一个选择器。"
    )
    args_schema: type[BaseModel] = BrowserActionInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""
    # 执行器在调用前绑定（见 function_call_agent._bind_tool_cancel_token）
    cancel_token: Any = None

    def _effective_session_key(self) -> str:
        raw = self.session_id or self.device_id or self.requester or "default"
        return str(raw).strip()[:200] or "default"

    def _cancel_worker(self, session_key: str) -> None:
        try:
            _call_worker(
                {
                    "action": "cancel",
                    "session_id": session_key,
                    "requester": self.requester,
                    "device_id": self.device_id,
                },
                timeout=5,
            )
        except Exception:
            logger.warning(
                "停止浏览器会话失败（会话可能已结束）: %s", session_key, exc_info=True
            )

    def _run(self, **kwargs: Any) -> str:
        session_key = self._effective_session_key()
        cancel_token = self.cancel_token
        if cancel_token is not None and cancel_token.is_cancelled():
            return json.dumps(
                {
                    "ok": False,
                    "cancelled": True,
                    "session_id": session_key,
                    "error": "用户已停止浏览器操作",
                    "error_code": "cancelled",
                },
                ensure_ascii=False,
            )

        payload = {
            "action": _normalize_text(kwargs.get("action") or "navigate").lower(),
            "url": _normalize_text(kwargs.get("url")),
            "selector": _normalize_text(kwargs.get("selector")),
            "text": str(kwargs.get("text") or ""),
            "wait_ms": int(kwargs.get("wait_ms") or 0),
            "timeout": int(kwargs.get("timeout") or 30000),
            "requester": _normalize_text(kwargs.get("requester") or self.requester),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            "session_id": _normalize_text(self.session_id),
        }

        # 看门狗：用户停止 → 立刻关闭 worker 页面，打断正在 await 的 Playwright 动作。
        stop_watch = threading.Event()
        cancelled = threading.Event()

        def _watch_cancel() -> None:
            while not stop_watch.wait(0.3):
                if cancel_token is None or not cancel_token.is_cancelled():
                    continue
                cancelled.set()
                self._cancel_worker(session_key)
                return

        watchdog = threading.Thread(
            target=_watch_cancel, name="browser-action-cancel", daemon=True
        )
        if cancel_token is not None:
            watchdog.start()
        try:
            result = _call_worker(payload)
        finally:
            stop_watch.set()
            if watchdog.is_alive():
                watchdog.join(timeout=1)

        if cancelled.is_set() or (
            cancel_token is not None and cancel_token.is_cancelled()
        ):
            result = {
                "ok": False,
                "cancelled": True,
                "session_id": session_key,
                "error": "用户已停止浏览器操作",
                "error_code": "cancelled",
            }

        if not isinstance(result, dict):
            result = {"ok": False, "error": str(result), "session_id": session_key}
        result = annotate_desktop_unavailable(result)
        result.setdefault("session_id", session_key)
        # 截图只走工作台后端接口，不回灌模型上下文/工具消息（base64 会撑爆上下文，
        # 且页面可能含登录态/隐私内容）。模型需要页面事实时用 snapshot 的 text/elements。
        image_base64 = result.pop("image_base64", None)
        image_data_url = result.pop("image_data_url", None)
        if image_base64 or image_data_url:
            result["image_available"] = True
        # 工具声明「可视化作业面」：右侧工作台据此展示浏览器画面（即使本次动作失败，
        # 用户也能看到当前页面，便于判断登录页/验证码/页面结构）。只有真正拿到了
        # worker 会话（ok 或 session_id）才打开——连接未配置/设备离线时不弹空面板。
        if (
            payload["action"] not in {"cancel", "close"}
            and not result.get("cancelled")
            and self.session_id
            and (result.get("ok") or result.get("session_id"))
        ):
            result.setdefault(
                "workbench",
                {
                    "type": "browser_session",
                    "id": session_key,
                    "title": str(result.get("title") or "浏览器"),
                    "url": str(result.get("url") or payload.get("url") or ""),
                    "device_id": _normalize_text(self.device_id),
                },
            )
        return json.dumps(result, ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def browser_action(**kwargs: Any) -> BaseTool:
    """工厂函数：返回浏览器自动化工具。"""
    return BrowserActionTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
    )
