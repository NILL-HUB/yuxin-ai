"""ASGI 入口请求体编码错误处理：非法编码应返回 400，而非 500。

历史缺陷：客户端提交非 UTF-8（或残缺字节）请求体时，`request.get_json()` 抛
UnicodeDecodeError 冒泡为 500 + 整段堆栈日志，误导排障方向。

覆盖方式：① 断言处理器已注册在 Quart 应用上（未注册即退回 500）；
② 直接驱动处理器断言 400 与错误码。真实路由链路的端到端验证见
`docs/research/2026-10-11-user-perspective-e2e-findings.md`（curl 非 UTF-8 请求体 → 400）。
"""
import asyncio

import app.http.asgi_app as asgi_app


def test_unicode_decode_error_handler_registered():
    """处理器必须挂在 Quart 应用上（未注册即退回 500）。"""
    assert UnicodeDecodeError in asgi_app.quart_app.error_handler_spec[None][None]


def test_unicode_decode_error_handler_returns_400():
    async def _run():
        async with asgi_app.quart_app.test_request_context(
            "/assistant-agent/chat", method="POST"
        ):
            resp = await asgi_app._handle_unicode_decode_error(
                UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
            )
            return resp, await resp.get_json()

    resp, payload = asyncio.run(_run())
    assert resp.status_code == 400
    assert payload["code"] == "invalid_encoding"
    assert "UTF-8" in payload["message"]
