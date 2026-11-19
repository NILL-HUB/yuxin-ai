"""Socket.IO 允许来源：HTTP 白名单 + Electron file:// 的 `null`。

桌面客户端打包后渲染进程是 `file://` 页面，WebSocket 握手 Origin 为 `null`；
只放行 Socket.IO（HTTP CORS 不变），且连接仍需 auth token 认证。
"""

from internal.extension.socketio_extension import (
    resolve_cors_settings,
    resolve_socketio_origins,
)


def test_socketio_origins_adds_electron_null_origin():
    origins, credentials = resolve_socketio_origins(
        {
            "CORS_ALLOW_ORIGINS": ["http://localhost:3000"],
            "CORS_SUPPORTS_CREDENTIALS": True,
        }
    )

    assert "http://localhost:3000" in origins
    assert "null" in origins
    assert "file://" in origins
    assert credentials is True


def test_http_cors_does_not_allow_null_origin():
    origins, _ = resolve_cors_settings({"CORS_ALLOW_ORIGINS": ["http://localhost:3000"]})

    assert "null" not in origins


def test_socketio_origins_keeps_default_when_unconfigured():
    origins, _ = resolve_socketio_origins({})

    assert "http://localhost:5173" in origins
    assert "null" in origins
