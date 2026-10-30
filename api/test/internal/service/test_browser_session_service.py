"""浏览器会话工作台服务：归属校验与 worker 载荷。

不启动真实 Playwright：本测试只覆盖「谁能看」「传给 worker 什么」两条契约。
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import NotFoundException
from internal.service.browser_session_service import BrowserSessionService


class _Query:
    def __init__(self, conversation):
        self._conversation = conversation

    def filter(self, *args, **kwargs):
        return self

    def one_or_none(self):
        return self._conversation


class _Db:
    def __init__(self, conversation):
        self.session = SimpleNamespace(query=lambda model: _Query(conversation))


def _service(conversation):
    service = BrowserSessionService.__new__(BrowserSessionService)
    service.db = _Db(conversation)
    return service


def test_read_snapshot_returns_image_for_owned_conversation(monkeypatch):
    conversation = SimpleNamespace(desktop_device_id="dev-1")
    service = _service(conversation)
    session_id = str(uuid4())
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {
            "ok": True,
            "url": "https://example.com/login",
            "title": "Login",
            "image_data_url": "data:image/jpeg;base64,abc",
            "width": 1280,
            "height": 800,
        }

    monkeypatch.setattr(service, "_call_worker", fake_call_worker)

    result = service.read_snapshot(
        account_id="acct-1", session_id=session_id, device_id=""
    )

    assert result["ok"] is True
    assert result["image_data_url"].startswith("data:image/jpeg;base64,")
    assert captured["action"] == "screenshot"
    assert captured["session_id"] == session_id
    assert captured["device_id"] == "dev-1"


def test_read_snapshot_rejects_other_accounts_conversation():
    service = _service(None)

    with pytest.raises(NotFoundException):
        service.read_snapshot(account_id="acct-1", session_id=str(uuid4()))


def test_read_snapshot_passes_through_no_session(monkeypatch):
    service = _service(SimpleNamespace(desktop_device_id=""))
    monkeypatch.setattr(
        service,
        "_call_worker",
        lambda payload: {
            "ok": False,
            "error": "浏览器会话不存在或已结束",
            "error_code": "no_session",
        },
    )

    result = service.read_snapshot(
        account_id="acct-1", session_id=str(uuid4())
    )

    assert result["ok"] is False
    assert result["error_code"] == "no_session"


def test_close_session_sends_close_action(monkeypatch):
    service = _service(SimpleNamespace(desktop_device_id="dev-2"))
    session_id = str(uuid4())
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True}

    monkeypatch.setattr(service, "_call_worker", fake_call_worker)

    result = service.close_session(account_id="acct-1", session_id=session_id)

    assert result["ok"] is True
    assert captured["action"] == "close"
    assert captured["session_id"] == session_id
    assert captured["device_id"] == "dev-2"
