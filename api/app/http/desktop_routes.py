"""桌面客户端路由模块。

- GET /desktop-config：引导配置（公开、无鉴权）
- POST /desktop/devices/register：设备注册（需登录）
- GET /desktop/devices：设备列表（需登录）
- PATCH /desktop/devices/<device_id>：更新设备展示名/默认标记（需登录）
- POST /desktop/devices/<device_id>/revoke：吊销设备（需登录）
- POST /desktop/gateway/result：设备网关结果回传（设备 Bearer 鉴权，非账号）

设备注册用于打通「服务端 → 宿主机 worker」链路：桌面端上报 bridge 地址与
随机 token，服务端按账号动态解析，替代静态 DESKTOP_BRIDGE_* 配置。
"""

import logging

from quart import Response, request

from app.http.support import _ok
from internal.entity.assistant_agent_entity import ASSISTANT_AGENT_DISPLAY_NAME

_registered = False


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/desktop-config")
    async def async_desktop_config() -> Response:
        """返回桌面客户端连接地址：优先 admin 配置的 api_origin（desktop_client_config 表），
        未配置时回退当前服务器同源。公开、无鉴权；该接口是桌面端引导入口，
        DB 不可用（如迁移未执行）时必须回退同源，不得 500。"""
        scheme = request.headers.get("X-Forwarded-Proto") or request.scheme
        host = request.headers.get("X-Forwarded-Host") or request.host
        same_origin = f"{scheme}://{host}"
        api_origin = same_origin
        try:
            from app.http.support import _to_thread
            from internal.service.desktop_client_config_service import (
                DesktopClientConfigService,
            )

            service = DesktopClientConfigService()
            api_origin = await _to_thread(service.resolve_api_origin, same_origin)
        except Exception:
            logging.exception("读取桌面客户端连接配置失败，回退同源 %s", same_origin)
        return _ok(
            {
                "app_name": ASSISTANT_AGENT_DISPLAY_NAME,
                "api_origin": api_origin,
                "api_prefix": "/api",
            }
        )

    @quart_app.get("/desktop/update-manifest")
    async def async_desktop_update_manifest() -> Response:
        """返回更新推送门控清单：{enabled, feed_url}。

        桌面端在检查更新前先请求本接口，管理员关闭推送（update_enabled=false）时
        客户端静默跳过检查，从而实现「由 admin 决定是否推送给用户」。
        公开、无鉴权；DB 不可用时按「不推送」回退（安全默认，避免误推），不得 500。"""
        manifest = {"enabled": False, "feed_url": ""}
        try:
            from app.http.support import _to_thread
            from internal.service.desktop_client_config_service import (
                DesktopClientConfigService,
            )

            service = DesktopClientConfigService()
            manifest = await _to_thread(service.resolve_update_manifest)
        except Exception:
            logging.exception("读取桌面端更新推送配置失败，回退为不推送")
        return _ok(manifest)

    @quart_app.get("/app-update-manifest")
    async def async_app_update_manifest() -> Response:
        """App 更新门控清单（公开、无鉴权）。

        与桌面 `/desktop/update-manifest` 同策但互相独立：管理员可只推桌面、
        只推 App，或都关。读不到发布目录的 latest.json 时返回「无更新」而不是
        报错（上游尚未发布是常态）。
        """
        manifest = {"enabled": False, "feed_url": "", "version": "", "url": ""}
        try:
            from app.http.support import _to_thread
            from internal.service.desktop_client_config_service import (
                DesktopClientConfigService,
            )

            service = DesktopClientConfigService()
            manifest = await _to_thread(service.resolve_app_update_manifest)
        except Exception:
            logging.exception("读取 App 更新配置失败，回退为不推送")
        return _ok(manifest)

    @quart_app.get("/client-downloads")
    async def async_client_downloads() -> Response:
        """返回桌面客户端 / Android App 的下载信息（公开、无鉴权）。

        数据源：admin「全局控制 → 桌面客户端」的下载配置；桌面直链未配置但配置了
        更新包地址时，从 latest.yml 解析当前版本。DB/上游不可用时按「无可用平台」
        回退，前端整体隐藏下载入口，不得 500。
        """
        empty = {
            "available": False,
            "url": "",
            "version": "",
            "size": 0,
            "source": "",
            "icon_url": "",
        }
        payload = {"enabled": False, "desktop": dict(empty), "android": dict(empty)}
        try:
            from app.http.support import _to_thread
            from internal.service.desktop_client_config_service import (
                DesktopClientConfigService,
            )

            service = DesktopClientConfigService()
            payload = await _to_thread(service.resolve_downloads)
        except Exception:
            logging.exception("读取客户端下载配置失败，回退为无可用平台")
        return _ok(payload)

    @quart_app.post("/desktop/devices/register")
    async def async_desktop_device_register() -> Response:
        """桌面端登录后注册设备：上报 bridge 地址与访问 token（服务端加密存储）。"""
        from app.http import asgi_app as a
        from internal.service.desktop_device_service import DesktopDeviceService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            device = await a._to_thread(
                a._get_service(DesktopDeviceService).register,
                account_id=account.id,
                device_id=str(payload.get("device_id") or ""),
                bridge_origin=str(payload.get("bridge_origin") or ""),
                bridge_token=str(payload.get("bridge_token") or ""),
                name=str(payload.get("name") or ""),
                platform=str(payload.get("platform") or ""),
                os_name=str(payload.get("os_name") or ""),
                os_version=str(payload.get("os_version") or ""),
                arch=str(payload.get("arch") or ""),
                client_version=str(payload.get("client_version") or ""),
            )
        except Exception as exc:
            from internal.exception import CustomException

            if isinstance(exc, CustomException):
                return a._json_resp(code="validate_error", message=str(exc.message), data={}, status=400)
            logging.exception("设备注册失败")
            return a._json_resp(code="fail", message="设备注册失败", data={}, status=500)
        return a._ok(device)

    @quart_app.get("/desktop/devices")
    async def async_desktop_device_list() -> Response:
        """列出当前账号已注册的桌面设备（token 脱敏）。

        默认不返回已解绑设备（解绑即从列表消失，避免「解绑了还在」）；
        `include_revoked=1` 仅供管理/排障显式查看。
        """
        from app.http import asgi_app as a
        from internal.service.desktop_device_service import DesktopDeviceService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        include_revoked = str(request.args.get("include_revoked") or "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        devices = await a._to_thread(
            a._get_service(DesktopDeviceService).list_devices,
            account.id,
            include_revoked=include_revoked,
        )
        return a._ok(devices)

    @quart_app.patch("/desktop/devices/<string:device_id>")
    async def async_desktop_device_update(device_id: str) -> Response:
        """更新设备展示名 / 默认标记（重命名、设为默认；仅限本人设备）。"""
        from app.http import asgi_app as a
        from internal.exception import NotFoundException
        from internal.service.desktop_device_service import DesktopDeviceService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            device = await a._to_thread(
                a._get_service(DesktopDeviceService).update_device,
                account.id,
                device_id,
                name=payload.get("name") if "name" in payload else None,
                is_default=payload.get("is_default") if "is_default" in payload else None,
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except Exception as exc:
            from internal.exception import CustomException

            if isinstance(exc, CustomException):
                return a._json_resp(code="validate_error", message=str(exc.message), data={}, status=400)
            logging.exception("设备更新失败")
            return a._json_resp(code="fail", message="设备更新失败", data={}, status=500)
        return a._ok(device)

    @quart_app.post("/desktop/devices/<string:device_id>/revoke")
    async def async_desktop_device_revoke(device_id: str) -> Response:
        """吊销设备：吊销后服务端不再向该设备转发本机操作。"""
        from app.http import asgi_app as a
        from internal.service.desktop_device_service import DesktopDeviceService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        await a._to_thread(
            a._get_service(DesktopDeviceService).revoke, account.id, device_id
        )
        return a._ok({"revoked": True})

    @quart_app.post("/desktop/gateway/result")
    async def async_desktop_gateway_result() -> Response:
        """设备网关结果回传（设备侧调用）：Bearer = 该设备的 bridge_token。

        上行方向无 NAT 问题，因此走 HTTP 而非 WS；服务端按 request_id 唤醒等待侧，
        无人等待（超时/重启）时按一次性语义静默丢弃。"""
        from app.http import asgi_app as a
        from internal.service.desktop_device_service import DesktopDeviceService
        from internal.service.device_gateway_service import DeviceGatewayService

        auth_header = str(request.headers.get("Authorization") or "")
        token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        payload = await request.get_json(force=True, silent=True) or {}
        device_id = str(payload.get("device_id") or "").strip()
        request_id = str(payload.get("request_id") or "").strip()
        if not device_id or not request_id or not token:
            return a._json_resp(
                code="validate_error",
                message="device_id/request_id/token 不能为空",
                data={},
                status=400,
            )

        verified = await a._to_thread(
            a._get_service(DesktopDeviceService).verify_bridge_token, device_id, token
        )
        if not verified:
            return a._json_resp(code="unauthorized", message="设备凭证无效", data={}, status=401)

        published = await a._to_thread(
            a._get_service(DeviceGatewayService).publish_result,
            request_id,
            ok=bool(payload.get("ok")),
            result=payload.get("result"),
            error=str(payload.get("error") or ""),
        )
        if not published:
            return a._json_resp(code="fail", message="结果回传通道不可用", data={}, status=503)
        return a._ok({"accepted": True})
