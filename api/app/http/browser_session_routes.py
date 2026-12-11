"""浏览器会话工作台路由（用户侧）。

右侧工作台在浏览器自动化执行时展示当前页面画面：
- GET  /space/browser-sessions/<session_id>       读取会话截图（?device_id=…）
- POST /space/browser-sessions/<session_id>/close 主动关闭会话

``session_id`` 就是平台会话 id（conversation_id，与 browser_action 的 session_id
同键）。归属校验在 BrowserSessionService 单一入口完成；这里只做 HTTP 映射。
"""

from __future__ import annotations

import logging

from quart import Response, request

_registered = False

logger = logging.getLogger(__name__)


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    async def _resolve_session():
        from app.http import asgi_app as a
        from internal.service.browser_session_service import BrowserSessionService

        account, err = await a._resolve_account()
        if err is not None:
            return None, None, err
        return account, a._get_service(BrowserSessionService), None

    @quart_app.get("/space/browser-sessions/<session_id>")
    async def async_browser_session_snapshot(session_id: str) -> Response:
        from app.http import asgi_app as a
        from internal.exception import NotFoundException

        account, service, err = await _resolve_session()
        if err is not None:
            return err
        device_id = str(request.args.get("device_id") or "").strip()
        tab = str(request.args.get("tab") or "").strip()
        try:
            result = await a._to_thread(
                service.read_snapshot,
                account_id=account.id,
                session_id=session_id,
                device_id=device_id,
                tab=tab,
            )
        except NotFoundException as exc:
            return a._json_resp(
                code="not_found", message=str(exc), data={}, status=404
            )
        return a._ok(result)

    @quart_app.post("/space/browser-sessions/<session_id>/action")
    async def async_browser_session_action(session_id: str) -> Response:
        """工作台手动浏览器操作（导航/后退/刷新/点击/输入等）。"""
        from app.http import asgi_app as a
        from internal.exception import NotFoundException

        account, service, err = await _resolve_session()
        if err is not None:
            return err
        body = await request.get_json(force=True, silent=True) or {}
        device_id = str(
            body.get("device_id") or request.args.get("device_id") or ""
        ).strip()
        try:
            result = await a._to_thread(
                service.execute_action,
                account_id=account.id,
                session_id=session_id,
                device_id=device_id,
                action=str(body.get("action") or ""),
                url=str(body.get("url") or ""),
                selector=str(body.get("selector") or ""),
                text=str(body.get("text") or ""),
                wait_ms=int(body.get("wait_ms") or 0),
                x=body.get("x"),
                y=body.get("y"),
                key=str(body.get("key") or ""),
                tab=str(body.get("tab") or ""),
            )
        except NotFoundException as exc:
            return a._json_resp(
                code="not_found", message=str(exc), data={}, status=404
            )
        except (TypeError, ValueError) as exc:
            return a._json_resp(
                code="validate_error", message=str(exc), data={}, status=400
            )
        return a._ok(result)

    @quart_app.post("/space/browser-sessions/<session_id>/close")
    async def async_browser_session_close(session_id: str) -> Response:
        from app.http import asgi_app as a
        from internal.exception import NotFoundException

        account, service, err = await _resolve_session()
        if err is not None:
            return err
        device_id = str(request.args.get("device_id") or "").strip()
        try:
            result = await a._to_thread(
                service.close_session,
                account_id=account.id,
                session_id=session_id,
                device_id=device_id,
            )
        except NotFoundException as exc:
            return a._json_resp(
                code="not_found", message=str(exc), data={}, status=404
            )
        return a._ok(result)

    @quart_app.get("/space/browser-sessions/<session_id>/handoff")
    async def async_browser_session_handoff(session_id: str) -> Response:
        """当前会话是否在等待用户完成页面操作（验证码/登录）。"""
        from app.http import asgi_app as a
        from internal.exception import NotFoundException

        account, service, err = await _resolve_session()
        if err is not None:
            return err
        try:
            result = await a._to_thread(
                service.get_handoff,
                account_id=account.id,
                session_id=session_id,
            )
        except NotFoundException as exc:
            return a._json_resp(
                code="not_found", message=str(exc), data={}, status=404
            )
        return a._ok(result)

    @quart_app.post("/space/browser-sessions/<session_id>/handoff/continue")
    async def async_browser_session_handoff_continue(session_id: str) -> Response:
        """用户完成页面操作后点「继续」：确认并唤醒等待中的 Agent。"""
        from app.http import asgi_app as a
        from internal.exception import NotFoundException

        account, service, err = await _resolve_session()
        if err is not None:
            return err
        try:
            result = await a._to_thread(
                service.continue_handoff,
                account_id=account.id,
                session_id=session_id,
            )
        except NotFoundException as exc:
            return a._json_resp(
                code="not_found", message=str(exc), data={}, status=404
            )
        return a._ok(result)
