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
