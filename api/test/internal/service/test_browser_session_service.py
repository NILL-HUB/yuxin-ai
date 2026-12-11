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

    def fake_call_worker(payload, *, timeout=20):
        captured.update(payload)
        captured["timeout"] = timeout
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
        lambda payload, *, timeout=20: {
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

    def fake_call_worker(payload, *, timeout=20):
        captured.update(payload)
        return {"ok": True}

    monkeypatch.setattr(service, "_call_worker", fake_call_worker)

    result = service.close_session(account_id="acct-1", session_id=session_id)

    assert result["ok"] is True
    assert captured["action"] == "close"
    assert captured["session_id"] == session_id
    assert captured["device_id"] == "dev-2"


def test_worker_call_injects_conversation_execution_target(monkeypatch):
    """工作台直调必须注入会话执行目标：云端会话不得回退到 legacy 默认设备。"""
    from internal.core.agent.execution_target_context import current_execution_target

    cloud_service = _service(SimpleNamespace(desktop_device_id=""))
    seen = {}

    def fake_call_worker(payload, *, timeout=20):
        seen["target"] = current_execution_target()
        return {"ok": True, "url": "", "title": "", "image_data_url": ""}

    monkeypatch.setattr(cloud_service, "_call_worker", fake_call_worker)
    cloud_service.read_snapshot(account_id="acct-1", session_id=str(uuid4()))
    assert seen["target"] is not None
    assert seen["target"].is_cloud

    device_service = _service(SimpleNamespace(desktop_device_id="dev-9"))
    monkeypatch.setattr(device_service, "_call_worker", fake_call_worker)
    device_service.read_snapshot(account_id="acct-1", session_id=str(uuid4()))
    assert seen["target"].is_device
    assert seen["target"].device_id == "dev-9"


def test_execute_action_validates_url_and_selector(monkeypatch):
    service = _service(SimpleNamespace(desktop_device_id="dev-1"))
    called = []
    monkeypatch.setattr(
        service, "_call_worker", lambda *a, **kw: called.append(a) or {"ok": True}
    )
    session_id = str(uuid4())

    bad_url = service.execute_action(
        account_id="acct-1",
        session_id=session_id,
        action="navigate",
        url="file:///etc/passwd",
    )
    assert bad_url["ok"] is False
    assert "http" in bad_url["error"]

    missing_selector = service.execute_action(
        account_id="acct-1", session_id=session_id, action="click"
    )
    assert missing_selector["ok"] is False
    assert called == []


def test_execute_action_reload_navigates_to_snapshot_url(monkeypatch):
    service = _service(SimpleNamespace(desktop_device_id=""))
    captured = {}

    monkeypatch.setattr(
        service,
        "read_snapshot",
        lambda **kwargs: {"ok": True, "url": "https://example.com/account"},
    )

    def fake_call_worker(payload, *, timeout=20):
        captured.update(payload)
        return {"ok": True}

    monkeypatch.setattr(service, "_call_worker", fake_call_worker)
    result = service.execute_action(
        account_id="acct-1", session_id=str(uuid4()), action="reload"
    )

    assert result["ok"] is True
    assert captured["action"] == "navigate"
    assert captured["url"] == "https://example.com/account"


def test_read_snapshot_prefers_workspace_channel(monkeypatch):
    """工作区模式：工作台必须读容器内浏览器，否则画面与 agent 执行面不一致。"""
    service = _service(SimpleNamespace(desktop_device_id=""))
    session_id = str(uuid4())
    monkeypatch.setattr(
        service,
        "_call_workspace_browser",
        lambda account_id, payload: {
            "ok": True,
            "screenshot_b64": "abc",
            "url": "https://example.com/login",
            "title": "Login",
        },
    )

    result = service.read_snapshot(account_id="acct-1", session_id=session_id)

    assert result["ok"] is True
    assert result["channel"] == "workspace"
    assert result["image_data_url"].startswith("data:image/png;base64,")


def test_execute_action_passes_manual_coordinates_to_workspace(monkeypatch):
    service = _service(SimpleNamespace(desktop_device_id=""))
    session_id = str(uuid4())
    captured = {}

    def fake_workspace(account_id, payload):
        captured.update(payload)
        return {"ok": True}

    monkeypatch.setattr(service, "_call_workspace_browser", fake_workspace)

    result = service.execute_action(
        account_id="acct-1",
        session_id=session_id,
        action="click_xy",
        x=120,
        y=340,
    )

    assert result["ok"] is True
    assert captured["action"] == "click_xy"
    assert captured["session_id"] == session_id
    assert captured["x"] == 120 and captured["y"] == 340


def test_execute_action_rejects_missing_coordinates(monkeypatch):
    service = _service(SimpleNamespace(desktop_device_id=""))
    monkeypatch.setattr(
        service, "_call_workspace_browser", lambda account_id, payload: {"ok": True}
    )

    result = service.execute_action(
        account_id="acct-1", session_id=str(uuid4()), action="click_xy"
    )

    assert result["ok"] is False
    assert "x/y" in result["error"]


# ── handoff：复用 pending tool_confirmation，不新建第二套等待状态 ──


def test_get_handoff_returns_pending_confirmation(monkeypatch):
    service = _service(SimpleNamespace(desktop_device_id=""))
    session_id = str(uuid4())
    monkeypatch.setattr(
        service,
        "_pending_handoff",
        lambda account_id, sid: SimpleNamespace(
            id=uuid4(),
            reason="浏览器等待人工操作：请完成验证码",
            tool_input={"url": "https://example.com/login"},
        ),
    )

    result = service.get_handoff(account_id="acct-1", session_id=session_id)

    assert result["ok"] is True
    assert result["active"] is True
    assert "验证码" in result["reason"]
    assert result["url"] == "https://example.com/login"


def test_get_handoff_inactive_without_pending(monkeypatch):
    service = _service(SimpleNamespace(desktop_device_id=""))
    monkeypatch.setattr(service, "_pending_handoff", lambda account_id, sid: None)

    result = service.get_handoff(account_id="acct-1", session_id=str(uuid4()))

    assert result["ok"] is True
    assert result["active"] is False


def test_continue_handoff_confirms_pending(monkeypatch):
    from internal.service import tool_confirmation_service as tcs

    service = _service(SimpleNamespace(desktop_device_id=""))
    session_id = str(uuid4())
    account_id = str(uuid4())
    row = SimpleNamespace(id=uuid4())
    account = SimpleNamespace(id=account_id)

    class _AccountQuery:
        def filter(self, *args, **kwargs):
            return self

        def one_or_none(self):
            return account

    monkeypatch.setattr(service, "_pending_handoff", lambda account_id, sid: row)
    service.db = SimpleNamespace(
        session=SimpleNamespace(query=lambda model: _AccountQuery())
    )
    monkeypatch.setattr(
        tcs.ToolConfirmationService,
        "confirm",
        lambda self, confirmation_id, account: SimpleNamespace(status="confirmed"),
    )

    result = service.continue_handoff(
        account_id=account_id, session_id=session_id
    )

    assert result["ok"] is True, result
    assert result["status"] == "confirmed"
    assert result["confirmation_id"] == str(row.id)


def test_continue_handoff_without_pending_is_readable(monkeypatch):
    service = _service(SimpleNamespace(desktop_device_id=""))
    monkeypatch.setattr(service, "_pending_handoff", lambda account_id, sid: None)

    result = service.continue_handoff(
        account_id="acct-1", session_id=str(uuid4())
    )

    assert result["ok"] is False
    assert result["error_code"] == "no_handoff"
    assert "等待继续" in result["error"]


def test_read_snapshot_passes_tab_and_returns_tabs(monkeypatch):
    """多标签：截图查询按 tab，返回标签列表供工作台切换。"""
    service = _service(SimpleNamespace(desktop_device_id=""))
    session_id = str(uuid4())
    captured = {}

    def fake_call_worker(payload, *, timeout=20):
        captured.update(payload)
        return {
            "ok": True,
            "url": "https://example.com",
            "title": "Example",
            "image_data_url": "data:image/png;base64,AAAA",
            "tab": "tab-2",
            "tabs": [{"id": "default"}, {"id": "tab-2"}],
        }

    monkeypatch.setattr(service, "_call_worker", fake_call_worker)

    result = service.read_snapshot(
        account_id="acct-1", session_id=session_id, tab="tab-2"
    )

    assert captured["tab"] == "tab-2"
    assert result["tab"] == "tab-2"
    assert len(result["tabs"]) == 2
