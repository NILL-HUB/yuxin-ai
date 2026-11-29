"""原生壳 origin 必须在 HTTP CORS 白名单内。

历史事故（2026-11-29）：`CORS_ALLOW_ORIGINS` 只有浏览器开发地址，没有
Capacitor 的 WebView origin（Android `https://localhost`、iOS
`capacitor://localhost`）与 Electron 的 `null`/`file://`。结果 App 内所有
HTTP 请求被浏览器按 CORS 拦截，前端只看到 `TypeError: Failed to fetch`，
服务端日志里连请求都没有——看起来像「密码错误但不提示」。

守卫：无论环境变量怎么配，这四个 origin 都必须被放行。
"""

from __future__ import annotations

import pytest

from internal.extension.socketio_extension import (
    CAPACITOR_ORIGINS,
    resolve_cors_settings,
)

REQUIRED_ORIGINS = (
    "https://localhost",  # Capacitor Android (androidScheme=https)
    "capacitor://localhost",  # Capacitor iOS
    "ionic://localhost",  # Capacitor（ionic 壳兼容）
)


def test_http_cors_still_rejects_null_origin():
    """`null` 可能来自沙箱 iframe，HTTP CORS 刻意不放行（桌面端走 Socket.IO 层）。"""
    origins, _ = resolve_cors_settings({"CORS_ALLOW_ORIGINS": ["http://localhost:3000"]})
    assert "null" not in origins
    assert "file://" not in origins


@pytest.mark.parametrize("origin", REQUIRED_ORIGINS)
def test_native_shell_origin_included(origin):
    origins, _ = resolve_cors_settings({"CORS_ALLOW_ORIGINS": "http://localhost:3000"})
    assert origin in origins


def test_capacitor_origin_list_covers_required_set():
    for origin in REQUIRED_ORIGINS:
        assert origin in CAPACITOR_ORIGINS


def test_business_origins_still_preserved():
    origins, credentials = resolve_cors_settings(
        {"CORS_ALLOW_ORIGINS": "https://yjwai.cn,http://localhost:3000"}
    )
    assert "https://yjwai.cn" in origins
    assert "http://localhost:3000" in origins
    assert credentials is True


def test_wildcard_with_credentials_is_still_rejected():
    origins, _ = resolve_cors_settings(
        {"CORS_ALLOW_ORIGINS": "*", "CORS_SUPPORTS_CREDENTIALS": True}
    )
    assert "*" not in origins


def test_allow_headers_cover_every_custom_header_the_clients_send():
    """允许头必须覆盖前端实际发送的全部自定义头。

    历史事故（2026-11-29）：`Access-Control-Allow-Headers` 是硬编码的
    `Content-Type, Authorization, X-Account-Id, X-Client-Type`，漏了
    `X-Device-Id` —— 而客户端一旦注册了设备（桌面/手机壳），**每个请求**
    都会带这个头（`ui/src/shared/utils/request.ts`），浏览器预检被拒后
    全部请求变 `Failed to fetch`。用户表现为「App 里登录成功后 API 全挂」，
    服务端日志里能看到请求却看不懂为什么前端说失败。

    这里直接断言响应头的取值，避免再有人只改常量忘了同步。
    """
    import asyncio

    import app.http.asgi_app as asgi_app

    client = asgi_app.quart_app.test_client()
    response = asyncio.run(
        client.get("/site/filing", headers={"Origin": "https://localhost"})
    )
    allowed = response.headers.get("Access-Control-Allow-Headers", "")
    lowered = {item.strip().lower() for item in allowed.split(",")}

    # 前端 request.ts 会设置的全部自定义头（新增时必须同步本断言）
    for header in (
        "content-type",
        "authorization",
        "x-account-id",
        "x-client-type",
        "x-device-id",
    ):
        assert header in lowered, f"缺少允许头 {header}（当前：{allowed}）"
