"""内容平台登录态路由（小红书/抖音等「自己账号」与「发布」的前置）。

- GET  /platform-sessions            登录态列表（脱敏）+ 平台目录（桌面端据此打开登录页）
- POST /platform-sessions            桌面端上报登录态（storage_state，服务端加密落库）
- POST /platform-sessions/<platform>/verify  记录一次成功校验（刷新时间）
- DELETE /platform-sessions/<platform>        退出登录（删记录；桌面端应同时清 persist 分区）

**为什么登录态由桌面端采集**：数据中心 IP + headless 浏览器是平台风控高危特征；
桌面端是用户本机真实 IP + 真实 Chromium，且 Electron 的 `persist:` 分区天然持久化登录态。
服务端只负责加密存储与状态管理（详见 docs/superpowers/plans/2026-10-14-xhs-chain-and-local-kb.md §A1）。
"""

import logging

from quart import Response, request

from app.http.support import _ok

_registered = False


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/platform-sessions")
    async def async_list_platform_sessions() -> Response:
        """登录态列表（脱敏）+ 平台目录。绝不回传 cookie 或加密串。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        from internal.service import PlatformSessionService
        from internal.service.platform_session_service import public_platform_catalog

        service = a._get_service(PlatformSessionService)
        sessions = await a._to_thread(service.list_sessions, account_id=account.id)
        return a._ok({"platforms": public_platform_catalog(), "sessions": sessions})

    @quart_app.post("/platform-sessions")
    async def async_save_platform_session() -> Response:
        """桌面端上报登录态（storage_state）。

        仅能为当前登录账号保存；storage_state 经 `tool_credential_encryptor` 加密后落库，
        接口只回脱敏结果。storage_state 为空视为「未完成登录」，返回 400 可读错误。
        """
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        platform = str(payload.get("platform") or "").strip()
        storage_state = payload.get("storage_state")
        device_id = str(payload.get("device_id") or "").strip()
        if not platform:
            return a._json_resp(
                code="validate_error", message="platform 不能为空", data={}, status=400
            )
        if not storage_state:
            return a._json_resp(
                code="validate_error",
                message="storage_state 为空：请确认已在弹出的登录窗口中完成扫码登录",
                data={},
                status=400,
            )
        from internal.exception import ValidateErrorException
        from internal.service import PlatformSessionService

        service = a._get_service(PlatformSessionService)
        try:
            saved = await a._to_thread(
                service.save_session,
                account_id=account.id,
                platform=platform,
                storage_state=storage_state,
                device_id=device_id,
            )
        except ValidateErrorException as exc:
            return a._json_resp(
                code="validate_error", message=str(exc.message), data={}, status=400
            )
        except Exception:
            logging.exception("保存平台登录态失败 account=%s platform=%s", account.id, platform)
            return a._json_resp(
                code="fail", message="保存平台登录态失败", data={}, status=500
            )
        return a._ok(saved)

    @quart_app.post("/platform-sessions/<string:platform>/verify")
    async def async_verify_platform_session(platform: str) -> Response:
        """记录一次成功校验（由带登录态执行的任务在成功时调用）。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        from internal.exception import ValidateErrorException
        from internal.service import PlatformSessionService

        service = a._get_service(PlatformSessionService)
        try:
            await a._to_thread(
                service.touch_verified, account_id=account.id, platform=platform
            )
            session = await a._to_thread(
                service.get_session, account_id=account.id, platform=platform
            )
        except ValidateErrorException as exc:
            return a._json_resp(
                code="validate_error", message=str(exc.message), data={}, status=400
            )
        return a._ok(session)

    @quart_app.delete("/platform-sessions/<string:platform>")
    async def async_delete_platform_session(platform: str) -> Response:
        """退出登录：删除登录态记录。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        from internal.exception import ValidateErrorException
        from internal.service import PlatformSessionService

        service = a._get_service(PlatformSessionService)
        try:
            removed = await a._to_thread(
                service.delete_session, account_id=account.id, platform=platform
            )
        except ValidateErrorException as exc:
            return a._json_resp(
                code="validate_error", message=str(exc.message), data={}, status=400
            )
        return a._ok({"platform": platform, "removed": bool(removed)})

    @quart_app.post("/platform-sessions/<string:platform>/qr")
    async def async_save_platform_qr(platform: str) -> Response:
        """桌面端上报登录二维码（data URL）或清除（{"clear": true}）。

        为什么需要：用户在对话里被要求扫码时，二维码应当**就在眼前**（动作卡内），
        而不是让他去别的窗口找。二维码是一次性临时图，登录完成/取消即清。
        """
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        from internal.exception import ValidateErrorException
        from internal.service import PlatformSessionService

        service = a._get_service(PlatformSessionService)
        try:
            if payload.get("clear"):
                await a._to_thread(service.clear_qr, account_id=account.id, platform=platform)
                session = await a._to_thread(
                    service.get_session, account_id=account.id, platform=platform
                )
                return a._ok(session)
            image = str(payload.get("qr_image") or "").strip()
            if not image:
                return a._json_resp(
                    code="validate_error", message="qr_image 不能为空", data={}, status=400
                )
            session = await a._to_thread(
                service.save_qr, account_id=account.id, platform=platform, qr_image=image
            )
        except ValidateErrorException as exc:
            return a._json_resp(
                code="validate_error", message=str(exc.message), data={}, status=400
            )
        return a._ok(session)

    @quart_app.post("/platform-sessions/<string:platform>/expire")
    async def async_expire_platform_session(platform: str) -> Response:
        """标记登录态失效（带登录态执行的任务判定 401/跳登录页时调用）。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        reason = str(payload.get("reason") or "").strip()
        from internal.exception import ValidateErrorException
        from internal.service import PlatformSessionService

        service = a._get_service(PlatformSessionService)
        try:
            await a._to_thread(
                service.mark_expired, account_id=account.id, platform=platform, reason=reason
            )
            session = await a._to_thread(
                service.get_session, account_id=account.id, platform=platform
            )
        except ValidateErrorException as exc:
            return a._json_resp(
                code="validate_error", message=str(exc.message), data={}, status=400
            )
        return a._ok(session)
