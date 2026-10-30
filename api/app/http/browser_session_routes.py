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
        try:
            result = await a._to_thread(
                service.read_snapshot,
                account_id=account.id,
                session_id=session_id,
                device_id=device_id,
            )
        except NotFoundException as exc:
            return a._json_resp(
                code="not_found", message=str(exc), data={}, status=404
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
