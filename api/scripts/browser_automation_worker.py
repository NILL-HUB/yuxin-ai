"""浏览器自动化 worker。

运行在隔离环境（宿主机或独立容器），通过受保护的本机 HTTP 接口接收平台请求，
使用 Playwright（异步 API）执行受限的浏览器操作。平台侧 `browser_action` 工具调用本服务。

为什么必须是**持久会话**（2026-10-30 修复）：
历史实现每次请求都 ``launch(browser) -> new_page() -> close()``，于是
``navigate`` 打开的页面在响应返回时就被销毁；紧接着的 ``type`` 请求拿到的是一个
全新空白页，``page.fill`` 只能等 30 秒超时——用户看到的正是
``Page.fill: Timeout 30000ms exceeded. waiting for locator(...)``。
浏览器自动化天然是「打开 → 读取 → 点击 → 填写 → 再读取」的多步过程，
因此本 worker 按 ``session_id``（平台传入 conversation_id）持有 context/page，
后续动作复用同一页面；会话空闲超时或显式 close/cancel 时才销毁。

取消模型：
- 所有 Playwright 调用都在**同一个 asyncio 事件循环线程**里执行；
- ``cancel`` / ``close`` 请求不拿会话动作锁，直接关闭页面 → 正在 await 的动作
  会以 ``Target closed`` 立即失败，而不是等满超时；
- 工具侧在用户点「停止」时经工具执行器发出 cancel，见 browser_action.py。

安全模型：
- 仅接受 Authorization: Bearer <BROWSER_AUTOMATION_TOKEN> 的请求。
- 仅允许 http/https URL，并拦截 localhost/私网/环回地址（SSRF 防护）。
- 每个会话独立 browser context；默认 headless；不读取本机文件/剪贴板。

依赖：pip install playwright && playwright install chromium
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hmac
import ipaddress
import json
import logging
import os
import sys
import re
import socket
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


logger = logging.getLogger("browser_automation_worker")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8766
MAX_TEXT_CHARS = 12000
MAX_ELEMENTS = 60
# 会话空闲回收：用户离开后浏览器不应永久占用内存/CPU。
SESSION_IDLE_SECONDS = 10 * 60
MAX_SESSIONS = 8
# 单次 locator 等待上限：30s 只会让失败体验更差；失败应尽快返回候选元素让模型纠正。
LOCATOR_TIMEOUT_CAP_MS = 10_000

_ALLOWED_ACTIONS = frozenset(
    {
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
        "wait",
        "close",
        "cancel",
        # 导出当前 storage_state（登录态），由主项目加密落库（2026-12-10 P0）
        "save_profile",
        # 清除会话内的 profile 应用（下次新建 context 不注入）
        "clear_profile",
        # 工作台手动接管（2026-12-11）：验证码/登录页由用户直接点画面、
        # 输入文字、按键，不经过 Agent 的 selector 定位。只在
        # BrowserSessionService 的手动动作白名单里开放，不进 browser_action schema。
        "click_xy",
        "type_text",
        "press_key",
        # 云端文件互传（2026-12-12）：主项目把文件 bytes/base64 随请求传入，
        # worker 不依赖共享文件系统；下载以 base64 返回，由主项目落文件中心。
        "upload_file",
        "download_file",
        # 多标签（2026-12-12）：tabs 列出标签，close_tab 关闭指定标签。
        "tabs",
        "close_tab",
    }
)

#: 同一会话最多保留的标签页数（控制内存；超出拒绝新建）。
MAX_TABS_PER_SESSION = 4

#: 云端文件互传单次上限（base64 后约 27MB，HTTP 可接受；超过拒绝，避免撑爆内存）。
MAX_TRANSFER_BYTES = 20 * 1024 * 1024

#: 手动接管动作：没有会话时必须返回 no_session，**不能**凭空新建空白页。
_MANUAL_ACTIONS = frozenset({"click_xy", "type_text", "press_key"})

#: 必须已有会话才能执行的动作（截图轮询与手动接管）。
_SESSION_REQUIRED_ACTIONS = frozenset({"screenshot"}) | _MANUAL_ACTIONS

#: 只读模式下拒绝的写动作（与工作区桥共用 browser_policy 单一实现）。
try:  # `python -m scripts.xxx` / 包内导入
    from scripts.browser_policy import (
        READ_ONLY_BLOCKED_ACTIONS as _READ_ONLY_BLOCKED_ACTIONS,
        normalize_origin as _normalize_origin,
        normalize_origins as _normalize_origins,
        policy_block_reason as _policy_block_reason_impl,
    )
except ImportError:  # `python scripts/browser_automation_worker.py` 直接运行
    from browser_policy import (  # type: ignore[no-redef]
        READ_ONLY_BLOCKED_ACTIONS as _READ_ONLY_BLOCKED_ACTIONS,
        normalize_origin as _normalize_origin,
        normalize_origins as _normalize_origins,
        policy_block_reason as _policy_block_reason_impl,
    )


def _policy_block_reason(
    session: "_Session", action: str, url: str = ""
) -> str:
    """会话策略校验：只读拒绝写动作；域名白名单拒绝越界导航/当前页。"""
    current_url = ""
    if not url and session.page is not None:
        try:
            current_url = session.page.url or ""
        except Exception:
            current_url = ""
    return _policy_block_reason_impl(
        read_only=session.read_only,
        allowed_origins=session.allowed_origins,
        action=action,
        current_url=current_url,
        target_url=url,
    )

# 代理软件的 **fake-IP** 段（Clash/Surge 默认 198.18.0.0/15，RFC 2544 基准测试段）。
# 实测（2026-10-14）：开着 fake-IP 代理的机器上，**任何域名**都解析到 198.18.x.x，
# 而 Python 的 ipaddress 把它判为 is_private → 旧实现会把**所有公网站点**当成私网拒绝，
# 浏览器工具在代理环境下整条不可用（症状：一律报「不允许访问私网地址」）。
# 该段不是真实可路由网段（无代理时不可达，有代理时由本机代理解析），放行不构成 SSRF。
_FAKE_IP_NETWORKS = (ipaddress.ip_network("198.18.0.0/15"),)


def _env(key: str, default: str = "") -> str:
    return str(os.environ.get(key, default) or "").strip()


def _is_fake_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(ip in network for network in _FAKE_IP_NETWORKS)


def _safe_url(url: str) -> str:
    """校验并规范化 URL，阻止 SSRF 到本机/私网。

    判定顺序：字面本机地址 → 字面私网 IP → 域名解析后再查一遍（解析结果含私网即拒绝）。
    代理 fake-IP 段（198.18.0.0/15）放行——见上方注释（否则代理环境下公网也不可用）。
    解析出的地址**无法解析成 IP** 时按可疑处理（fail-closed）。
    """
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("仅支持 http/https URL")
    host = parsed.hostname.lower().rstrip(".")

    def _assert_address_allowed(address: str) -> None:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            # 解析结果不是合法 IP（DNS 劫持/异常返回）→ 拒绝，不给 SSRF 留缝
            raise ValueError(f"目标地址解析异常，已拒绝：{address}") from exc
        if _is_fake_ip(ip):
            return
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise ValueError("不允许访问私网地址")

    if host in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("不允许访问本机地址")

    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        _assert_address_allowed(str(literal_ip))
        return parsed.geturl()

    # 域名：解析后再逐个检查
    try:
        infos = socket.getaddrinfo(
            host, parsed.port or (443 if parsed.scheme == "https" else 80)
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"无法解析目标地址: {exc}") from exc
    for info in infos:
        _assert_address_allowed(str(info[4][0]))
    return parsed.geturl()


def _session_key(payload: dict[str, Any]) -> str:
    """浏览器会话键：优先平台会话 id（conversation_id），否则设备/账号兜底。

    同一会话内的多次 browser_action 必须命中同一个页面；这里不做哈希，保持键可读，
    便于日志排障。长度截断防止异常超长 key。
    """
    raw = (
        payload.get("session_id")
        or payload.get("conversation_id")
        or payload.get("device_id")
        or payload.get("requester")
        or "default"
    )
    return str(raw).strip()[:200] or "default"


def _validate_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """校验浏览器操作参数，返回错误 dict 或 None。"""
    action = str(payload.get("action") or "navigate").strip().lower()
    url = str(payload.get("url") or "").strip()
    selector = str(payload.get("selector") or "").strip()
    text = str(payload.get("text") or "")
    if action not in _ALLOWED_ACTIONS:
        return {"ok": False, "error": f"不支持的浏览器操作: {action}"}
    if action in {"navigate", "console"} and not url:
        return {"ok": False, "error": f"{action} 操作需要 url"}
    if action in {"click", "type", "scroll"} and not selector:
        return {"ok": False, "error": f"{action} 操作需要 selector"}
    if action == "type" and not text:
        return {"ok": False, "error": "type 操作需要 text"}
    if action == "press" and not text:
        return {"ok": False, "error": "press 操作需要按键（如 Enter/Escape，可按需带 selector 定位）"}
    if action == "click_xy":
        if payload.get("x") is None or payload.get("y") is None:
            return {"ok": False, "error": "click_xy 操作需要 x/y 坐标（viewport 像素）"}
    if action == "type_text" and not text:
        return {"ok": False, "error": "type_text 操作需要 text"}
    if action == "press_key" and not (text or str(payload.get("key") or "").strip()):
        return {"ok": False, "error": "press_key 操作需要按键名（如 Enter/Escape/Tab）"}
    if action == "upload_file":
        if not selector:
            return {"ok": False, "error": "upload_file 操作需要 selector"}
        if not str(payload.get("file_b64") or "").strip():
            return {"ok": False, "error": "upload_file 操作需要 file_b64（文件内容）"}
        if not str(payload.get("file_name") or "").strip():
            return {"ok": False, "error": "upload_file 操作需要 file_name"}
        encoded = str(payload.get("file_b64") or "")
        if len(encoded) > (MAX_TRANSFER_BYTES * 4 // 3 + 1024):
            return {
                "ok": False,
                "error": f"上传文件超过 {MAX_TRANSFER_BYTES // (1024 * 1024)}MB 限制",
                "error_code": "file_too_large",
            }
    if action == "download_file" and not selector:
        return {"ok": False, "error": "download_file 操作需要 selector"}
    if action == "close_tab" and not str(payload.get("tab") or "").strip():
        return {"ok": False, "error": "close_tab 操作需要 tab"}
    return None


def _normalize_selector(selector: str) -> str:
    return str(selector or "").strip()


def _is_probably_css(selector: str) -> bool:
    raw = _normalize_selector(selector)
    if not raw:
        return False
    if raw.startswith(("css=", "xpath=", "text=", "role=", "placeholder=", "label=", "testid=")):
        return True
    # 纯文本（含空格/中文）优先按可见文本找；CSS 选择器通常含 . # [ > : 或标签名
    return bool(re.search(r"[.#\[\]>:=()]", raw))


class _Session:
    """一个浏览器会话（conversation）的持久页面。"""

    __slots__ = (
        "key",
        "context",
        "page",
        "tabs",
        "current_tab",
        "lock",
        "last_used",
        "last_action",
        "read_only",
        "allowed_origins",
        "closed",
        "cancelled",
    )

    def __init__(self, key: str, context: Any, page: Any) -> None:
        self.key = key
        self.context = context
        self.page = page
        # 多标签（2026-12-12）：同一个会话 context 下的多个 page，
        # tab_id -> page；默认标签永远叫 default。
        self.tabs: dict[str, Any] = {"default": page}
        self.current_tab = "default"
        self.lock = asyncio.Lock()
        now = time.monotonic()
        # last_used：最后一次被任何请求触碰（含工作台截图轮询），只用于观测；
        # last_action：最后一次真实页面动作。空闲回收只看它——否则工作台每 2s
        # 截图会不断续命，Chromium 永不回收（2026-12-11 实测缺陷）。
        self.last_used = now
        self.last_action = now
        # 会话级策略（2026-12-12）：read_only 拒写动作；allowed_origins 限域名。
        self.read_only = False
        self.allowed_origins: tuple[str, ...] = ()
        self.closed = False
        self.cancelled = False


def _mark_touch(session: "_Session", action: str, now: float | None = None) -> None:
    """记录一次请求触碰；截图轮询只更新 last_used，不续 last_action。

    抽成纯函数便于单测：空闲回收依赖「截图不算使用」这一语义，回归时
    不能只靠集成测试发现。
    """
    current = time.monotonic() if now is None else now
    session.last_used = current
    if str(action or "").strip().lower() != "screenshot":
        session.last_action = current


def _apply_session_policy(session: "_Session", payload: dict[str, Any]) -> None:
    """按本次 payload 更新会话策略；未传的字段保留会话已有设置。"""
    if payload.get("read_only") is not None:
        session.read_only = bool(payload.get("read_only"))
    if payload.get("allowed_origins") is not None:
        session.allowed_origins = _normalize_origins(payload.get("allowed_origins"))


class BrowserRuntime:
    """单事件循环线程 + 多会话 Playwright 运行时。

    所有 Playwright 对象只在 ``self._loop`` 线程内使用；HTTP 线程只做
    ``run_coroutine_threadsafe`` 提交与等待。这样 cancel/close 可以安全地在
    动作执行期间关闭页面，而不会触发 sync API 的线程亲和性错误。
    """

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        # 先建好所有状态再启动线程：_run_loop 会立刻 set _started，属性晚于
        # thread.start() 赋值会触发 AttributeError（实测 2026-10-30）。
        self._sessions: dict[str, _Session] = {}
        self._playwright: Any = None
        self._browser: Any = None
        self._reaper: asyncio.Task | None = None
        # 待注入的 storage_state（key → dict）：主项目在 payload 里随请求传入，
        # 新建 context 时消费一次（之后由 context 自身持有登录态）。
        self._pending_states: dict[str, dict] = {}
        # 已应用过 profile 的会话键：用于 clear_profile 与观测（不重复注入）
        self._profile_keys: set[str] = set()
        self._started = threading.Event()
        self._thread = threading.Thread(
            target=self._run_loop, name="browser-automation-loop", daemon=True
        )
        self._thread.start()
        self._started.wait(timeout=5)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._reaper = self._loop.create_task(self._reap_forever())
        self._started.set()
        self._loop.run_forever()

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        validation_error = _validate_payload(payload)
        if validation_error is not None:
            return validation_error
        timeout_ms = max(int(payload.get("timeout") or 30000), 1000)
        # HTTP 客户端本身的超时是 timeout + 30s；这里再多给 10s 收尾，避免客户端先断。
        wait_seconds = (timeout_ms / 1000) + 10
        future = asyncio.run_coroutine_threadsafe(self._handle(payload), self._loop)
        try:
            return future.result(timeout=wait_seconds)
        except Exception as exc:  # noqa: BLE001 - 统一转成可读结果
            future.cancel()
            logger.warning("浏览器动作执行失败: %s", exc, exc_info=True)
            return {"ok": False, "error": f"浏览器操作失败: {exc}", "error_code": "runtime_error"}

    async def _handle(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action") or "navigate").strip().lower()
        key = _session_key(payload)
        # 登录态随请求传入（主项目从加密 profile 解出）：先登记，等
        # `_get_or_create` 新建 context 时消费。已存在的会话不重复注入
        # （否则每次请求都覆盖 context，登录态反而丢）。
        incoming_state = payload.get("storage_state")
        if isinstance(incoming_state, dict) and incoming_state.get("cookies"):
            if key not in self._sessions:
                self._pending_states[key] = incoming_state
        if action == "close":
            await self._close_key(key)
            return {"ok": True, "action": "close", "session_id": key, "closed": True}
        if action == "cancel":
            await self._cancel_key(key)
            return {"ok": True, "action": "cancel", "session_id": key, "cancelled": True}
        if action == "save_profile":
            # 导出当前登录态（storage_state），交给主项目加密落库。
            # 要求会话存在（没打开过浏览器就没有可保存的登录态）。
            session = self._sessions.get(key)
            if session is None or session.closed:
                return {
                    "ok": False,
                    "action": action,
                    "session_id": key,
                    "error": "浏览器会话不存在或已结束，请先打开页面并登录",
                    "error_code": "no_session",
                }
            if session.lock.locked():
                return {
                    "ok": False,
                    "action": action,
                    "session_id": key,
                    "error": "浏览器正在执行操作，请稍后重试",
                    "error_code": "busy",
                }
            try:
                state = await session.context.storage_state()
            except Exception as exc:
                return await self._error_result(
                    session, f"读取登录态失败: {exc}", "storage_state_error"
                )
            cookies = state.get("cookies") if isinstance(state, dict) else None
            return {
                "ok": True,
                "action": action,
                "session_id": key,
                "storage_state": state,
                "cookie_count": len(cookies or []),
            }
        if action == "clear_profile":
            # 只清「会话内已应用的 profile」标记：不动 context（当前页面继续可用），
            # 下次新建 context 时不再注入。用户「退出登录」时用。
            self._profile_keys.discard(key)
            return {"ok": True, "action": action, "session_id": key, "cleared": True}

        timeout_ms = max(int(payload.get("timeout") or 30000), 1000)
        wait_ms = max(int(payload.get("wait_ms") or 0), 0)
        url = str(payload.get("url") or "").strip()

        # 纯截图用于工作台实时画面：没有会话时返回明确 no_session，不偷偷新建空白页。
        # 工作台手动接管动作（click_xy/type_text/press_key）同样只能作用于已有会话。
        if action in _SESSION_REQUIRED_ACTIONS and key not in self._sessions:
            return {
                "ok": False,
                "action": action,
                "session_id": key,
                "error": "浏览器会话不存在或已结束",
                "error_code": "no_session",
            }

        session = await self._get_or_create(key)
        # 工作台每 2s 轮询截图：动作执行中不要在锁上排队（否则 30s 动作会堆
        # 十几个截图请求），直接告诉前端 busy，下一轮再来。
        if action == "screenshot" and session.lock.locked():
            return {
                "ok": False,
                "action": action,
                "session_id": key,
                "error": "浏览器正在执行操作，请稍后刷新",
                "error_code": "busy",
            }
        async with session.lock:
            tab_id = str(payload.get("tab") or "default").strip()[:80] or "default"
            if action == "tabs":
                return await self._tabs_result(session, key)
            if action == "close_tab":
                if tab_id == "default":
                    return {
                        "ok": False,
                        "action": action,
                        "session_id": key,
                        "error": "默认标签不能关闭",
                        "error_code": "invalid_tab",
                    }
                closed = await self._close_tab(session, tab_id)
                result = await self._tabs_result(session, key)
                result["closed"] = closed
                return result
            try:
                await self._page_for_tab(session, tab_id)
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "action": action,
                    "session_id": key,
                    "error": str(exc),
                    "error_code": "tab_limit",
                }
            # 工作台每 2s 轮询截图：它只是「看」，不是「用」。不续 last_action，
            # 否则空闲回收永远不触发（2026-12-11 缺陷）。
            _mark_touch(session, action)
            _apply_session_policy(session, payload)
            policy_block = _policy_block_reason(
                session, action, url if action == "navigate" else ""
            )
            if policy_block:
                return {
                    "ok": False,
                    "action": action,
                    "session_id": key,
                    "error": policy_block,
                    "error_code": "policy_blocked",
                    "retryable": False,
                    "policy": {
                        "read_only": session.read_only,
                        "allowed_origins": list(session.allowed_origins),
                    },
                }
            try:
                if action == "navigate":
                    await self._navigate(session, url, timeout_ms, wait_ms)
                    return await self._page_result(session, action)
                if action == "snapshot":
                    if url:
                        await self._navigate(session, url, timeout_ms, wait_ms)
                    return await self._page_result(session, action)
                if action == "back":
                    await session.page.go_back(
                        wait_until="domcontentloaded", timeout=timeout_ms
                    )
                    if wait_ms:
                        await session.page.wait_for_timeout(wait_ms)
                    return await self._page_result(session, action)
                if action == "click":
                    selector = _normalize_selector(str(payload.get("selector") or ""))
                    locator = await self._resolve_locator(
                        session.page, selector, timeout_ms
                    )
                    if locator is None:
                        return await self._error_result(
                            session,
                            f"找不到可点击的元素: {selector}",
                            "selector_not_found",
                        )
                    await locator.click(timeout=min(timeout_ms, LOCATOR_TIMEOUT_CAP_MS))
                    if wait_ms:
                        await session.page.wait_for_timeout(wait_ms)
                    return await self._page_result(session, action)
                if action == "type":
                    selector = _normalize_selector(str(payload.get("selector") or ""))
                    text = str(payload.get("text") or "")
                    locator = await self._resolve_locator(
                        session.page, selector, timeout_ms
                    )
                    if locator is None:
                        locator = await self._fallback_input_locator(
                            session.page, selector, text
                        )
                    if locator is None:
                        return await self._error_result(
                            session,
                            f"找不到可填写的输入框: {selector}",
                            "selector_not_found",
                        )
                    try:
                        await locator.fill(
                            text, timeout=min(timeout_ms, LOCATOR_TIMEOUT_CAP_MS)
                        )
                    except Exception:
                        # 少数自定义组件不接受 fill：聚焦后逐字符输入兜底
                        await locator.click(
                            timeout=min(timeout_ms, LOCATOR_TIMEOUT_CAP_MS)
                        )
                        await session.page.keyboard.type(text, delay=10)
                    if wait_ms:
                        await session.page.wait_for_timeout(wait_ms)
                    return await self._page_result(session, action)
                if action == "scroll":
                    selector = _normalize_selector(str(payload.get("selector") or ""))
                    locator = await self._resolve_locator(
                        session.page, selector, timeout_ms
                    )
                    if locator is None:
                        return await self._error_result(
                            session,
                            f"找不到要滚动到的元素: {selector}",
                            "selector_not_found",
                        )
                    await locator.scroll_into_view_if_needed(
                        timeout=min(timeout_ms, LOCATOR_TIMEOUT_CAP_MS)
                    )
                    if wait_ms:
                        await session.page.wait_for_timeout(wait_ms)
                    return await self._page_result(session, action)
                if action == "press":
                    selector = _normalize_selector(str(payload.get("selector") or ""))
                    key_name = str(payload.get("text") or "").strip()
                    if selector:
                        locator = await self._resolve_locator(
                            session.page, selector, timeout_ms
                        )
                        if locator is None:
                            return await self._error_result(
                                session,
                                f"找不到按键目标: {selector}",
                                "selector_not_found",
                            )
                        await locator.press(key_name)
                    else:
                        await session.page.keyboard.press(key_name)
                    if wait_ms:
                        await session.page.wait_for_timeout(wait_ms)
                    return await self._page_result(session, action)
                if action in _MANUAL_ACTIONS:
                    return await self._manual_action(session, action, payload)
                if action == "upload_file":
                    return await self._upload_file(session, payload, timeout_ms)
                if action == "download_file":
                    return await self._download_file(session, payload, timeout_ms)
                if action == "get_images":
                    images = await session.page.evaluate(
                        "() => Array.from(document.images).map(img => ({"
                        "src: img.currentSrc || img.src,"
                        "alt: img.alt || '',"
                        "width: img.naturalWidth || 0,"
                        "height: img.naturalHeight || 0}))"
                    )
                    return {
                        "ok": True,
                        "action": action,
                        "session_id": key,
                        "images": images,
                        "count": len(images),
                    }
                if action == "console":
                    collected: list[dict[str, str]] = []
                    session.page.on(
                        "console",
                        lambda msg: collected.append(
                            {"type": str(msg.type), "text": msg.text[:500]}
                        ),
                    )
                    session.page.on(
                        "pageerror",
                        lambda exc: collected.append(
                            {"type": "pageerror", "text": str(exc)[:500]}
                        ),
                    )
                    await self._navigate(session, url, timeout_ms, wait_ms or 300)
                    return {
                        "ok": True,
                        "action": action,
                        "session_id": key,
                        "url": session.page.url,
                        "title": await session.page.title(),
                        "console": collected,
                        "count": len(collected),
                    }
                if action == "screenshot":
                    return await self._screenshot_result(session)
                if action == "wait":
                    await session.page.wait_for_timeout(max(wait_ms, 100))
                    return await self._page_result(session, action)
                return {"ok": False, "error": f"不支持的动作: {action}"}
            except Exception as exc:  # noqa: BLE001
                if session.cancelled or session.closed:
                    return {
                        "ok": False,
                        "action": action,
                        "session_id": key,
                        "cancelled": True,
                        "error": "浏览器操作已停止",
                        "error_code": "cancelled",
                    }
                logger.warning(
                    "浏览器操作失败 session=%s action=%s: %s",
                    key,
                    action,
                    exc,
                    exc_info=True,
                )
                code = (
                    "timeout"
                    if "timeout" in type(exc).__name__.lower()
                    or "timeout" in str(exc).lower()
                    else "browser_error"
                )
                return await self._error_result(
                    session, f"浏览器操作失败: {exc}", code
                )

    # ── 会话生命周期 ─────────────────────────────────────────────────────

    async def _get_or_create(self, key: str) -> _Session:
        existing = self._sessions.get(key)
        if existing is not None and not existing.closed:
            return existing
        if existing is not None:
            self._sessions.pop(key, None)

        # 超过上限时关闭最久未**动作**的会话。用 last_action 而不是 last_used：
        # 工作台截图轮询不算使用，否则一个被盯着看的会话会把其它会话挤掉。
        if len(self._sessions) >= MAX_SESSIONS:
            oldest = min(self._sessions.values(), key=lambda item: item.last_action)
            await self._close_session(oldest)
            self._sessions.pop(oldest.key, None)

        await self._ensure_browser()
        # 登录态注入（2026-12-10 P0）：主项目从加密 profile 解出 storage_state
        # 随请求传入；新建 context 时应用一次，之后 context 自己持有。
        # 这是「登录一次、长期复用」的落地方式——worker 保持无状态，
        # profile 的加密存储与按账号隔离都在主项目侧。
        storage_state = self._pending_states.pop(key, None)
        context_kwargs: dict[str, Any] = {}
        if isinstance(storage_state, dict) and storage_state.get("cookies"):
            context_kwargs["storage_state"] = storage_state
            self._profile_keys.add(key)
            logger.info(
                "浏览器会话注入登录态 session=%s cookies=%d",
                key, len(storage_state.get("cookies") or []),
            )
        context = await self._browser.new_context(
            **context_kwargs,
            viewport={"width": 1280, "height": 800},
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            extra_http_headers={
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
        )
        page = await context.new_page()
        page.set_default_timeout(LOCATOR_TIMEOUT_CAP_MS)
        page.set_default_navigation_timeout(30000)
        page.on("dialog", lambda dialog: asyncio.ensure_future(dialog.dismiss()))
        session = _Session(key, context, page)
        self._sessions[key] = session
        logger.info("浏览器会话创建 session=%s 当前会话数=%s", key, len(self._sessions))
        return session

    async def _page_for_tab(self, session: _Session, tab_id: str) -> Any:
        """取/建会话内的标签页；切换 session.page/current_tab。"""
        tab_id = str(tab_id or "default").strip()[:80] or "default"
        page = session.tabs.get(tab_id)
        if page is not None and page.is_closed():
            session.tabs.pop(tab_id, None)
            page = None
        if page is None:
            if len(session.tabs) >= MAX_TABS_PER_SESSION:
                raise RuntimeError(
                    f"标签页数量已达上限（{MAX_TABS_PER_SESSION}）"
                )
            page = await session.context.new_page()
            page.set_default_timeout(LOCATOR_TIMEOUT_CAP_MS)
            page.set_default_navigation_timeout(30000)
            page.on(
                "dialog",
                lambda dialog: asyncio.ensure_future(dialog.dismiss()),
            )
            session.tabs[tab_id] = page
        session.page = page
        session.current_tab = tab_id
        return page

    async def _tabs_result(self, session: _Session, key: str) -> dict[str, Any]:
        tabs: list[dict[str, Any]] = []
        for tab_id, page in session.tabs.items():
            try:
                tabs.append(
                    {
                        "id": tab_id,
                        "url": page.url or "",
                        "title": await page.title(),
                    }
                )
            except Exception:
                tabs.append({"id": tab_id, "url": "", "title": ""})
        return {
            "ok": True,
            "action": "tabs",
            "session_id": key,
            "tab": session.current_tab,
            "tabs": tabs,
        }

    async def _close_tab(self, session: _Session, tab_id: str) -> bool:
        page = session.tabs.pop(tab_id, None)
        if page is None:
            return False
        try:
            if not page.is_closed():
                await page.close()
        except Exception:
            logger.debug("关闭标签页失败 tab=%s", tab_id, exc_info=True)
        if session.current_tab == tab_id:
            fallback = (
                "default"
                if "default" in session.tabs
                else next(iter(session.tabs), "")
            )
            if fallback:
                session.page = session.tabs[fallback]
                session.current_tab = fallback
        return True

    async def _ensure_browser(self) -> None:
        try:
            if self._browser is not None and self._browser.is_connected():
                return
        except Exception:
            pass
        if self._playwright is None:
            from playwright.async_api import async_playwright

            self._playwright = await async_playwright().start()
        # Docker 内以 root 运行时 Chromium 必须 no-sandbox；本地同样可用。
        self._browser = await self._playwright.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )

    async def _close_key(self, key: str) -> None:
        session = self._sessions.pop(key, None)
        if session is not None:
            await self._close_session(session)

    async def _cancel_key(self, key: str) -> None:
        session = self._sessions.get(key)
        if session is None:
            return
        session.cancelled = True
        # 不拿 session.lock：cancel 的语义就是打断正在持锁的动作。
        await self._close_session(session)
        self._sessions.pop(key, None)

    async def _close_session(self, session: _Session) -> None:
        if session.closed:
            return
        session.closed = True
        for tab_id, page in list(session.tabs.items()):
            try:
                if page is not None and not page.is_closed():
                    await page.close()
            except Exception:
                logger.debug(
                    "关闭浏览器标签失败 session=%s tab=%s",
                    session.key,
                    tab_id,
                    exc_info=True,
                )
        session.tabs = {}
        try:
            if session.context is not None:
                await session.context.close()
        except Exception:
            logger.debug("关闭浏览器上下文失败 session=%s", session.key, exc_info=True)

    async def _reap_forever(self) -> None:
        while True:
            try:
                await asyncio.sleep(60)
                now = time.monotonic()
                for session in list(self._sessions.values()):
                    if session.lock.locked():
                        continue
                    # 只看真实动作：工作台截图轮询不该让浏览器永久驻留。
                    if now - session.last_action > SESSION_IDLE_SECONDS:
                        logger.info("回收空闲浏览器会话 session=%s", session.key)
                        await self._close_session(session)
                        self._sessions.pop(session.key, None)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("浏览器会话回收失败", exc_info=True)

    # ── 页面动作 ─────────────────────────────────────────────────────────

    async def _navigate(
        self, session: _Session, url: str, timeout_ms: int, wait_ms: int
    ) -> None:
        safe_url = _safe_url(url)
        await session.page.goto(
            safe_url, wait_until="domcontentloaded", timeout=timeout_ms
        )
        # SPA 在 domcontentloaded 后仍会拉数据；给一个有限等待，但不能用 networkidle
        # 作为硬条件（长轮询/WebSocket 页面会永远不 idle）。
        try:
            await session.page.wait_for_load_state("load", timeout=min(5000, timeout_ms))
        except Exception:
            pass
        if wait_ms:
            await session.page.wait_for_timeout(wait_ms)

    async def _page_result(self, session: _Session, action: str) -> dict[str, Any]:
        page = session.page
        title = ""
        url = ""
        text = ""
        elements: list[dict[str, Any]] = []
        try:
            title = await page.title()
        except Exception:
            pass
        try:
            url = page.url or ""
        except Exception:
            pass
        try:
            text = await page.evaluate(
                "() => document.body ? document.body.innerText.slice(0, 12000) : ''"
            )
        except Exception:
            pass
        try:
            elements = await self._collect_elements(page)
        except Exception:
            logger.debug("收集页面元素失败 session=%s", session.key, exc_info=True)
        return {
            "ok": True,
            "action": action,
            "session_id": session.key,
            "tab": session.current_tab,
            "title": title or "",
            "url": url or "",
            "text": (text or "")[:MAX_TEXT_CHARS],
            "elements": elements,
            "element_count": len(elements),
            "policy": {
                "read_only": session.read_only,
                "allowed_origins": list(session.allowed_origins),
            },
        }

    async def _upload_file(
        self, session: _Session, payload: dict[str, Any], timeout_ms: int
    ) -> dict[str, Any]:
        """云端上传：主项目把文件内容以 base64 传入，worker 用内存 buffer 设置文件框。

        不依赖共享文件系统；工作区模式仍走 `/work` 路径（见
        agent_workspace_browser.py）。
        """
        selector = _normalize_selector(str(payload.get("selector") or ""))
        file_name = str(payload.get("file_name") or "").strip() or "upload.bin"
        file_mime = (
            str(payload.get("file_mime") or "").strip()
            or "application/octet-stream"
        )
        try:
            content = base64.b64decode(str(payload.get("file_b64") or ""), validate=True)
        except Exception:
            return {
                "ok": False,
                "action": "upload_file",
                "session_id": session.key,
                "error": "文件内容不是合法的 base64",
                "error_code": "invalid_file_payload",
            }
        if len(content) > MAX_TRANSFER_BYTES:
            return {
                "ok": False,
                "action": "upload_file",
                "session_id": session.key,
                "error": f"上传文件超过 {MAX_TRANSFER_BYTES // (1024 * 1024)}MB 限制",
                "error_code": "file_too_large",
            }
        await session.page.set_input_files(
            selector,
            {"name": file_name, "mimeType": file_mime, "buffer": content},
            timeout=min(timeout_ms, LOCATOR_TIMEOUT_CAP_MS),
        )
        files: list[dict[str, Any]] = []
        try:
            files = await session.page.eval_on_selector(
                selector,
                "el => el.files ? Array.from(el.files).map(f => ({name: f.name, size: f.size})) : []",
            )
        except Exception:
            # role=/text= 等非 CSS selector 无法直接 eval；上传本身已成功
            pass
        return {
            "ok": True,
            "action": "upload_file",
            "session_id": session.key,
            "file_name": file_name,
            "size": len(content),
            "files": files,
        }

    async def _download_file(
        self, session: _Session, payload: dict[str, Any], timeout_ms: int
    ) -> dict[str, Any]:
        """云端下载：点击下载并把内容以 base64 返回，由主项目落文件中心。

        临时文件在 finally 删除；超过上限直接拒绝，避免把大文件读进内存/上下文。
        """
        selector = _normalize_selector(str(payload.get("selector") or ""))
        tmp_fd, tmp_path = tempfile.mkstemp(prefix="browser-download-")
        os.close(tmp_fd)
        try:
            async with session.page.expect_download(timeout=timeout_ms) as info:
                await session.page.click(
                    selector, timeout=min(timeout_ms, LOCATOR_TIMEOUT_CAP_MS)
                )
            download = await info.value
            await download.save_as(tmp_path)
            size = os.path.getsize(tmp_path)
            if size > MAX_TRANSFER_BYTES:
                return {
                    "ok": False,
                    "action": "download_file",
                    "session_id": session.key,
                    "error": (
                        f"下载文件超过 {MAX_TRANSFER_BYTES // (1024 * 1024)}MB 限制"
                    ),
                    "error_code": "file_too_large",
                }
            with open(tmp_path, "rb") as fh:
                content = fh.read()
            return {
                "ok": True,
                "action": "download_file",
                "session_id": session.key,
                "download_b64": base64.b64encode(content).decode("ascii"),
                "filename": str(download.suggested_filename or "download"),
                "size": size,
            }
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    async def _manual_action(
        self, session: _Session, action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """工作台手动接管：用户直接点画面/输入/按键，不做 selector 定位。

        只返回轻量结果（url/title）：画面由工作台下一轮截图刷新，不需要把
        整页 text/elements 再回传一次。
        """
        page = session.page
        wait_ms = max(int(payload.get("wait_ms") or 0), 0)
        if action == "click_xy":
            try:
                x = float(payload.get("x"))
                y = float(payload.get("y"))
            except (TypeError, ValueError):
                return {
                    "ok": False,
                    "action": action,
                    "session_id": session.key,
                    "error": "click_xy 需要合法的 x/y 坐标",
                    "error_code": "invalid_coordinates",
                }
            await page.mouse.click(x, y)
        elif action == "type_text":
            await page.keyboard.type(str(payload.get("text") or ""), delay=10)
        elif action == "press_key":
            key_name = str(payload.get("key") or payload.get("text") or "").strip()
            await page.keyboard.press(key_name)
        else:  # pragma: no cover - 调用点已限定 _MANUAL_ACTIONS
            return {"ok": False, "error": f"不支持的手动动作: {action}"}
        if wait_ms:
            await page.wait_for_timeout(wait_ms)
        return {
            "ok": True,
            "action": action,
            "session_id": session.key,
            "tab": session.current_tab,
            "url": page.url or "",
            "title": await page.title(),
            "policy": {
                "read_only": session.read_only,
                "allowed_origins": list(session.allowed_origins),
            },
        }

    async def _screenshot_result(self, session: _Session) -> dict[str, Any]:
        png = await session.page.screenshot(
            type="jpeg", quality=65, full_page=False, timeout=LOCATOR_TIMEOUT_CAP_MS
        )
        encoded = base64.b64encode(png).decode("ascii")
        viewport = session.page.viewport_size or {"width": 1280, "height": 800}
        return {
            "ok": True,
            "action": "screenshot",
            "session_id": session.key,
            "title": await session.page.title(),
            "url": session.page.url or "",
            "image_mime": "image/jpeg",
            "image_base64": encoded,
            "image_data_url": f"data:image/jpeg;base64,{encoded}",
            "width": viewport.get("width", 1280),
            "height": viewport.get("height", 800),
            "tab": session.current_tab,
            "tabs": (await self._tabs_result(session, session.key))["tabs"],
            "policy": {
                "read_only": session.read_only,
                "allowed_origins": list(session.allowed_origins),
            },
        }

    async def _error_result(
        self, session: _Session, message: str, error_code: str
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "ok": False,
            "session_id": session.key,
            "tab": session.current_tab,
            "error": message,
            "error_code": error_code,
            "policy": {
                "read_only": session.read_only,
                "allowed_origins": list(session.allowed_origins),
            },
        }
        try:
            result["url"] = session.page.url or ""
            result["title"] = await session.page.title()
            result["elements"] = await self._collect_elements(session.page)
        except Exception:
            pass
        return result

    # ── 定位器 ───────────────────────────────────────────────────────────

    @staticmethod
    def _role_locator(page_or_frame: Any, spec: str) -> Any:
        """解析 ``role=button[name="登录"]`` 形式的 role 定位器。"""
        match = re.match(
            r"^([a-zA-Z]+)(?:\[name=(?:\"([^\"]+)\"|'([^']+)'|([^\]]+))\])?$",
            spec.strip(),
        )
        if not match:
            return page_or_frame.get_by_role(spec.strip())
        role = match.group(1)
        name = match.group(2) or match.group(3) or match.group(4)
        if name:
            return page_or_frame.get_by_role(role, name=name.strip())
        return page_or_frame.get_by_role(role)

    @classmethod
    def _locator_candidates(cls, page_or_frame: Any, selector: str) -> list[Any]:
        raw = _normalize_selector(selector)
        if not raw:
            return []
        if raw.startswith("css="):
            return [page_or_frame.locator(raw[4:])]
        if raw.startswith("xpath="):
            return [page_or_frame.locator(raw)]
        if raw.startswith("text="):
            return [page_or_frame.get_by_text(raw[5:], exact=False)]
        if raw.startswith("role="):
            return [cls._role_locator(page_or_frame, raw[5:])]
        if raw.startswith("placeholder="):
            return [page_or_frame.get_by_placeholder(raw[12:], exact=False)]
        if raw.startswith("label="):
            return [page_or_frame.get_by_label(raw[6:], exact=False)]
        if raw.startswith("testid="):
            return [page_or_frame.get_by_test_id(raw[7:])]
        candidates = [page_or_frame.locator(raw)]
        # 裸文本（如「登录」）补一个可见文本定位；CSS 选择器失败时也可能命中按钮文字。
        if not _is_probably_css(raw):
            candidates.append(page_or_frame.get_by_text(raw, exact=False))
        return candidates

    async def _resolve_locator(
        self, page: Any, selector: str, timeout_ms: int
    ) -> Any | None:
        """在主页与所有 iframe 中查找选择器，返回第一个可见元素。

        失败时不重试同一个选择器——调用方会返回 ``elements`` 候选，让模型按页面
        实际状态重建选择器（与 ZCode 的 snapshot→locator 工作流同源）。
        """
        budget = min(timeout_ms, LOCATOR_TIMEOUT_CAP_MS)
        frames = [page.main_frame, *[frame for frame in page.frames if frame != page.main_frame]]
        last_error: Exception | None = None
        for frame in frames:
            for locator in self._locator_candidates(frame, selector):
                try:
                    count = await locator.count()
                except Exception as exc:  # 非法 CSS 等
                    last_error = exc
                    continue
                if count <= 0:
                    continue
                target = locator.first if count > 1 else locator
                try:
                    await target.wait_for(state="visible", timeout=budget)
                    return target
                except Exception as exc:
                    last_error = exc
                    continue
        if last_error is not None:
            logger.info("定位失败 selector=%s: %s", selector, last_error)
        return None

    async def _fallback_input_locator(
        self, page: Any, selector: str, text: str
    ) -> Any | None:
        """选择器找不到时，按输入框类型/名称/占位符与待填文本做保守兜底。

        登录页最常见的情况：模型给出 ``input[placeholder]`` 这种过于宽泛的选择器，
        或页面用 React 动态挂载导致 CSS 路径失效。这里只在高置信度时兜底：
        - 文本像邮箱（含 @ / email）→ 优先 type=email 或名称含 email/邮箱；
        - selector 含 password → 优先 type=password；
        - 只有一个可见输入框 → 直接用它；
        - 否则不猜，返回 None 让模型重新 snapshot 选择。
        """
        hints = f"{selector} {text}".lower()
        email_hint = "@" in text or "email" in hints or "邮箱" in hints
        password_hint = "password" in hints or "密码" in hints
        phone_hint = any(token in hints for token in ("phone", "tel", "手机", "电话"))
        username_hint = any(token in hints for token in ("username", "account", "账号", "用户名"))

        frames = [page.main_frame, *[frame for frame in page.frames if frame != page.main_frame]]
        candidates: list[tuple[int, Any, dict[str, Any]]] = []
        for frame in frames:
            locator = frame.locator(
                "input:not([type=hidden]), textarea, [contenteditable='true']"
            )
            try:
                count = await locator.count()
            except Exception:
                continue
            for index in range(min(count, 40)):
                element = locator.nth(index)
                try:
                    if not await element.is_visible():
                        continue
                    info = await element.evaluate(
                        """el => ({
                            tag: (el.tagName || '').toLowerCase(),
                            type: (el.getAttribute('type') || '').toLowerCase(),
                            name: (el.getAttribute('name') || '').toLowerCase(),
                            id: (el.id || '').toLowerCase(),
                            placeholder: (el.getAttribute('placeholder') || '').toLowerCase(),
                            aria: (el.getAttribute('aria-label') || '').toLowerCase(),
                            autocomplete: (el.getAttribute('autocomplete') || '').toLowerCase(),
                            value: String(el.value || '')
                        })"""
                    )
                except Exception:
                    continue
                haystack = " ".join(
                    str(info.get(key) or "")
                    for key in ("name", "id", "placeholder", "aria", "autocomplete", "type")
                )
                score = 0
                input_type = str(info.get("type") or "")
                if email_hint and (
                    input_type == "email"
                    or "email" in haystack
                    or "邮箱" in haystack
                    or "e-mail" in haystack
                ):
                    score += 6
                if password_hint and (
                    input_type == "password" or "password" in haystack or "密码" in haystack
                ):
                    score += 8
                if phone_hint and (
                    input_type in {"tel", "number"} or "phone" in haystack or "手机" in haystack
                ):
                    score += 5
                if username_hint and any(
                    token in haystack for token in ("username", "account", "user", "账号", "用户名")
                ):
                    score += 4
                if info.get("tag") == "input":
                    score += 1
                if not info.get("value"):
                    score += 1
                if score > 0:
                    candidates.append((score, element, info))

        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        best_score, best_element, best_info = candidates[0]
        # 只有一个可见输入框时允许无提示兜底；否则必须有明确语义命中。
        if len(candidates) == 1 or best_score >= 3:
            logger.info(
                "输入框兜底命中 selector=%s type=%s name=%s score=%s",
                selector,
                best_info.get("type"),
                best_info.get("name"),
                best_score,
            )
            return best_element
        return None

    # ── 页面元素快照 ─────────────────────────────────────────────────────

    async def _collect_elements(self, page: Any) -> list[dict[str, Any]]:
        """收集可见交互元素与建议选择器，供模型下一轮准确操作。

        只读、无副作用；输出是「页面事实」而不是指令（页面内容不可信）。
        """
        script = """
        () => {
          const out = [];
          const seen = new Set();
          const selectorFor = (el) => {
            if (el.id) return '#' + CSS.escape(el.id);
            const name = el.getAttribute('name');
            if (name) return el.tagName.toLowerCase() + '[name="' + CSS.escape(name) + '"]';
            const type = el.getAttribute('type');
            if (type && el.tagName.toLowerCase() === 'input') {
              return 'input[type="' + CSS.escape(type) + '"]';
            }
            const placeholder = el.getAttribute('placeholder');
            if (placeholder) {
              return el.tagName.toLowerCase() + '[placeholder="' + CSS.escape(placeholder) + '"]';
            }
            const aria = el.getAttribute('aria-label');
            if (aria) return '[aria-label="' + CSS.escape(aria) + '"]';
            const role = el.getAttribute('role');
            const label = (el.innerText || el.textContent || '').trim();
            // 纯文本按钮/链接：让模型可以直接用 text=登录 定位，而不是猜 CSS 路径
            if (label) return 'text=' + label.slice(0, 80);
            if (role) return 'role=' + role;
            return '';
          };
          const visible = (el) => {
            const rect = el.getBoundingClientRect();
            const style = getComputedStyle(el);
            return rect.width > 0 && rect.height > 0 &&
              style.visibility !== 'hidden' && style.display !== 'none';
          };
          const nodes = document.querySelectorAll(
            'input,textarea,select,button,a,[role=button],[contenteditable=true]'
          );
          for (const el of nodes) {
            if (out.length >= 60) break;
            if (!visible(el)) continue;
            const tag = el.tagName.toLowerCase();
            const type = (el.getAttribute('type') || '').toLowerCase();
            const isField = tag === 'input' || tag === 'textarea' || tag === 'select'
              || el.isContentEditable;
            // 绝不把输入框的值回传给模型/日志：登录密码、邮箱、验证码都可能在这里。
            // 只给「是否已有值」这一布尔事实，供模型判断是否需要填写。
            const rawValue = String(el.value || '');
            const text = isField ? '' : (el.innerText || el.textContent || '').trim().slice(0, 80);
            const key = [tag, type, el.id, el.getAttribute('name'), text,
              el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || ''].join('|');
            if (seen.has(key)) continue;
            seen.add(key);
            out.push({
              tag,
              type,
              id: el.id || '',
              name: el.getAttribute('name') || '',
              placeholder: el.getAttribute('placeholder') || '',
              aria_label: el.getAttribute('aria-label') || '',
              text,
              value_present: Boolean(rawValue),
              selector: selectorFor(el),
              disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
            });
          }
          return out;
        }
        """
        results: list[dict[str, Any]] = []
        frames = [page.main_frame, *[frame for frame in page.frames if frame != page.main_frame]]
        for frame_index, frame in enumerate(frames):
            try:
                items = await frame.evaluate(script)
            except Exception:
                continue
            if not isinstance(items, list):
                continue
            for item in items:
                if len(results) >= MAX_ELEMENTS:
                    return results
                if not isinstance(item, dict):
                    continue
                item["frame_index"] = frame_index
                results.append(item)
        return results


# 进程级单例：HTTP 线程共享同一个事件循环与浏览器。
_RUNTIME: BrowserRuntime | None = None
_RUNTIME_LOCK = threading.Lock()


def _get_runtime() -> BrowserRuntime:
    global _RUNTIME
    with _RUNTIME_LOCK:
        if _RUNTIME is None:
            _RUNTIME = BrowserRuntime()
        return _RUNTIME


def _run_playwright(payload: dict[str, Any]) -> dict[str, Any]:
    """执行一次浏览器动作（同步入口，供 HTTP handler 与单测调用）。"""
    validation_error = _validate_payload(payload)
    if validation_error is not None:
        return validation_error
    try:
        return _get_runtime().run(payload)
    except Exception as exc:  # noqa: BLE001 - 缺依赖/启动失败给可读错误
        logger.warning("浏览器 worker 不可用: %s", exc, exc_info=True)
        return {
            "ok": False,
            "error": (
                "浏览器 worker 未就绪：请确认已安装 playwright 与 chromium"
                f"（{exc}）"
            ),
            "error_code": "worker_unavailable",
        }


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _authorized(self) -> bool:
        expected = _env("BROWSER_AUTOMATION_TOKEN")
        if not expected:
            return False
        header = str(self.headers.get("Authorization", ""))
        if not header.lower().startswith("bearer "):
            return False
        return hmac.compare_digest(header[7:].strip(), expected)

    def do_POST(self):
        if self.path.rstrip("/") != "/browser":
            self._json_response({"ok": False, "error": "not found"}, status=404)
            return
        if not self._authorized():
            self._json_response({"ok": False, "error": "unauthorized"}, status=401)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            self._json_response({"ok": False, "error": "invalid json"}, status=400)
            return
        result = _run_playwright(payload)
        self._json_response(result)

    def _json_response(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _ensure_browsers_path() -> None:
    """冻结（PyInstaller）环境下把 Playwright 浏览器路径指向标准安装位置。

    PyInstaller 打包后 playwright 认为自己是「随包分发版」，把 browsers 解析到
    `driver/package/.local-browsers`（exe 内，不存在）——实测报
    `Executable doesn't exist at ...\_MEIxxxx\playwright\driver\package\.local-browsers\...`。
    这里在 import playwright 之前把环境变量指向系统标准位置
    （`playwright install chromium` 的默认落点），用户机器已装好即可直接用。
    """
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    if getattr(sys, "frozen", False):
        default = os.path.join(os.environ.get("LOCALAPPDATA", ""), "ms-playwright")
        if os.path.isdir(default):
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = default


def main() -> None:
    _ensure_browsers_path()
    parser = argparse.ArgumentParser(description="Browser automation worker")
    parser.add_argument("--host", default=_env("BROWSER_AUTOMATION_HOST", DEFAULT_HOST))
    parser.add_argument(
        "--port",
        type=int,
        default=int(_env("BROWSER_AUTOMATION_PORT", str(DEFAULT_PORT))),
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    if not _env("BROWSER_AUTOMATION_TOKEN"):
        logger.error("BROWSER_AUTOMATION_TOKEN 未配置，拒绝启动")
        raise SystemExit(1)
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    logger.info("Browser automation worker listening on %s:%s", args.host, args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
