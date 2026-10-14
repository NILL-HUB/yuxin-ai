"""腾讯云回复回调路由测试：路径密钥鉴权、报文宽容解析、业务转发。"""

import asyncio
from types import SimpleNamespace

import app.http.asgi_app as asgi_app
from app.http import support
from app.http.sms_callback_routes import register_routes

register_routes(asgi_app.quart_app)


class _FakeSmsService:
    def get_config(self):
        return {"callback_secret": "secret-abc"}


class _FakeReplyService:
    def __init__(self):
        self.calls = []

    def handle_inbound(self, phone, content):
        self.calls.append((phone, content))
        return {"ok": True, "resolved": "confirm", "tool_name": "os_system_control"}


def _setup(monkeypatch):
    reply_service = _FakeReplyService()
    services = {"SmsService": _FakeSmsService(), "SmsReplyService": reply_service}
    monkeypatch.setattr(support, "_get_service", lambda cls: services.get(cls.__name__))
    return reply_service


def test_rejects_wrong_callback_secret(monkeypatch):
    reply_service = _setup(monkeypatch)

    async def _run():
        async with asgi_app.quart_app.test_client() as client:
            resp = await client.post(
                "/sms/tx-callback/wrong-secret",
                json={"PhoneNumber": "13800000000", "ReplyContent": "Y 1a2b3c"},
            )
            return resp, await resp.json

    resp, payload = asyncio.run(_run())
    assert resp.status_code == 403
    assert reply_service.calls == []


def test_accepts_and_dispatches_with_valid_secret(monkeypatch):
    reply_service = _setup(monkeypatch)

    async def _run():
        async with asgi_app.quart_app.test_client() as client:
            resp = await client.post(
                "/sms/tx-callback/secret-abc",
                json={"PhoneNumber": "13800000000", "ReplyContent": "Y 1a2b3c"},
            )
            return resp, await resp.json

    resp, payload = asyncio.run(_run())
    assert resp.status_code == 200
    assert payload["data"]["handled"] is True
    assert payload["data"]["resolved"] == "confirm"
    assert reply_service.calls == [("13800000000", "Y 1a2b3c")]


def test_malformed_payload_is_accepted_without_processing(monkeypatch):
    reply_service = _setup(monkeypatch)

    async def _run():
        async with asgi_app.quart_app.test_client() as client:
            resp = await client.post(
                "/sms/tx-callback/secret-abc",
                json={"foo": "bar"},
            )
            return resp, await resp.json

    resp, payload = asyncio.run(_run())
    assert resp.status_code == 200
    assert payload["data"]["handled"] is False
    assert payload["data"]["reason"] == "malformed_payload"
    assert reply_service.calls == []


def test_tolerates_alternate_field_names(monkeypatch):
    """腾讯云字段名以官方文档为准；此处宽容解析 phone/Mobile 与 content/Reply。"""
    reply_service = _setup(monkeypatch)

    async def _run():
        async with asgi_app.quart_app.test_client() as client:
            resp = await client.post(
                "/sms/tx-callback/secret-abc",
                json={"Mobile": "13800000000", "content": "改进一下"} ,
            )
            return resp, await resp.json

    resp, payload = asyncio.run(_run())
    assert resp.status_code == 200
    assert reply_service.calls == [("13800000000", "改进一下")]
