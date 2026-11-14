"""Web Push 订阅路由（用户端）。

- `GET  /push/vapid-public-key`：下发 VAPID 公钥（订阅时作为 applicationServerKey）
- `POST /push/web-subscribe`：登记/刷新浏览器订阅（幂等）
- `DELETE /push/web-unsubscribe`：退订单条或全部
- `GET  /push/web-status`：当前账号的订阅列表 + 通道开关

只服务用户端（登录账号）；管理端配置在 `/admin/push-config` 既有板块。
"""

from quart import request

_registered = False


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/push/vapid-public-key")
    async def web_push_vapid_public_key():
        from app.http import asgi_app as a
        from internal.service.push_config_service import PushConfigService

        def _read():
            service = PushConfigService()
            keys = service.ensure_vapid_keys()
            config = service.get_config()
            webpush = dict(config.get("webpush") or {})
            return {
                "public_key": keys["public_key"],
                "enabled": bool(webpush.get("enabled")),
            }

        account, err = await a._resolve_account()
        if err is not None:
            return err
        result = await a._to_thread(_read)
        return a._ok(result)

    @quart_app.post("/push/web-subscribe")
    async def web_push_subscribe():
        from app.http import asgi_app as a
        from internal.service.web_push_service import WebPushService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        endpoint = str(payload.get("endpoint") or "").strip()
        keys = payload.get("keys") if isinstance(payload.get("keys"), dict) else {}
        p256dh = str(keys.get("p256dh") or payload.get("p256dh") or "").strip()
        auth = str(keys.get("auth") or payload.get("auth") or "").strip()
        if not endpoint or not p256dh or not auth:
            return a._json_resp(
                code="validate_error",
                message="订阅参数不完整（endpoint / keys.p256dh / keys.auth）",
                status=400,
            )
        user_agent = str(request.headers.get("User-Agent") or "")
        try:
            result = await a._to_thread(
                a._get_service(WebPushService).subscribe,
                account.id,
                endpoint=endpoint,
                p256dh=p256dh,
                auth=auth,
                user_agent=user_agent,
            )
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        return a._ok(result)

    @quart_app.delete("/push/web-unsubscribe")
    async def web_push_unsubscribe():
        from app.http import asgi_app as a
        from internal.service.web_push_service import WebPushService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        endpoint = str(payload.get("endpoint") or request.args.get("endpoint") or "").strip()
        result = await a._to_thread(
            a._get_service(WebPushService).unsubscribe, account.id, endpoint=endpoint
        )
        return a._ok(result)

    @quart_app.get("/push/web-status")
    async def web_push_status():
        from app.http import asgi_app as a
        from internal.service.push_config_service import PushConfigService
        from internal.service.web_push_service import WebPushService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        def _read():
            config = PushConfigService().get_config()
            webpush = dict(config.get("webpush") or {})
            return {
                "enabled": bool(webpush.get("enabled")),
                "subscriptions": WebPushService().list_subscriptions(account.id),
            }

        result = await a._to_thread(_read)
        return a._ok(result)

    @quart_app.post("/push/web-test")
    async def web_push_test():
        """给当前账号发一条测试推送（需已订阅；用于联调开关是否真的生效）。"""
        from app.http import asgi_app as a
        from internal.service.web_push_service import WebPushService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(WebPushService).send_test, account.id
        )
        return a._ok(result)
