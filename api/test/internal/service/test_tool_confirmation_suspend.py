"""审批通知 / 兜底扫描测试（阶段 1：可看可决可通知）。"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.service import tool_confirmation_service as tcs


class _FakeWS:
    def __init__(self):
        self.calls = []

    def emit_to_account(self, account_id, event, payload):
        self.calls.append((account_id, event, payload))


class _FakeGateway:
    def __init__(self):
        self.calls = []

    def notify_account(self, account_id, *, title, body, click_url="", data=None):
        self.calls.append({"account_id": str(account_id), "title": title, "body": body, "data": data or {}})
        return {"ok": True}


def _patch_notify_env(monkeypatch):
    fake_ws = _FakeWS()
    fake_gateway = _FakeGateway()
    import internal.lib.websocket_manager as wsm

    monkeypatch.setattr(wsm, "ws_manager", fake_ws)

    class _Injector:
        def get(self, cls):
            return fake_gateway

    monkeypatch.setattr("app.http.module.injector", _Injector())
    return fake_ws, fake_gateway


def _confirmation(**overrides):
    base = {
        "id": uuid4(),
        "owner_account_id": uuid4(),
        "tool_name": "os_terminal",
        "risk_level": "high",
        "execution_summary": "执行命令 rm -rf 前请确认",
        "reason": "Agent 调用高风险工具",
        "conversation_id": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_notify_required_emits_ws_and_push_with_deep_link(monkeypatch):
    fake_ws, fake_gateway = _patch_notify_env(monkeypatch)
    confirmation = _confirmation()

    tcs.notify_confirmation_required(confirmation)

    assert len(fake_ws.calls) == 1
    account_id, event, payload = fake_ws.calls[0]
    assert account_id == confirmation.owner_account_id
    assert event == tcs.CONFIRMATION_REQUIRED_EVENT
    assert payload["confirmation_id"] == str(confirmation.id)
    assert payload["deep_link"] == f"/approvals?confirmation_id={confirmation.id}"

    assert len(fake_gateway.calls) == 1
    assert "os_terminal" in fake_gateway.calls[0]["title"]
    assert fake_gateway.calls[0]["data"]["confirmation_id"] == str(confirmation.id)


def test_notify_required_degrades_silently(monkeypatch):
    class _BoomWS:
        def emit_to_account(self, *args, **kwargs):
            raise RuntimeError("ws down")

    class _BoomInjector:
        def get(self, cls):
            raise RuntimeError("push down")

    import internal.lib.websocket_manager as wsm

    monkeypatch.setattr(wsm, "ws_manager", _BoomWS())
    monkeypatch.setattr("app.http.module.injector", _BoomInjector())

    tcs.notify_confirmation_required(_confirmation())  # 不应抛出


def test_notify_resolved_emits_ws_only(monkeypatch):
    fake_ws, fake_gateway = _patch_notify_env(monkeypatch)
    confirmation = _confirmation()

    tcs.notify_confirmation_resolved(confirmation, status="confirmed")

    assert fake_ws.calls[0][1] == tcs.CONFIRMATION_RESOLVED_EVENT
    assert fake_ws.calls[0][2]["status"] == "confirmed"
    assert fake_gateway.calls == []


class _QueryStub:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_a, **_k):
        return self

    def order_by(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def all(self):
        return self._rows


class _SessionStub:
    def __init__(self, rows=None):
        self._rows = rows or []
        self.added = []

    def query(self, *_a, **_k):
        return _QueryStub(self._rows)

    def add(self, value):
        self.added.append(value)

    def commit(self):
        pass


class _DBStub:
    def __init__(self, session):
        self.session = session

    @contextmanager
    def auto_commit(self):
        yield self.session


def _service_with_rows(rows):
    service = tcs.ToolConfirmationService.__new__(tcs.ToolConfirmationService)
    service.db = _DBStub(_SessionStub(rows))
    return service


def test_expire_stale_confirmations_cancels_and_notifies(monkeypatch):
    rows = [_confirmation(reason="待确认"), _confirmation(reason="待确认")]
    service = _service_with_rows(rows)
    updates = []
    resolved = []
    monkeypatch.setattr(
        tcs.ToolConfirmationService, "update", lambda self, row, **kw: updates.append((row, kw))
    )
    monkeypatch.setattr(tcs, "notify_confirmation_resolved", lambda c, *, status: resolved.append((c, status)))

    result = service.expire_stale_confirmations()

    assert result == {"expired": 2, "scanned": 2}
    assert all(kw["status"] == "cancelled" for _row, kw in updates)
    assert all("审批超时自动取消" in kw["reason"] for _row, kw in updates)
    assert [status for _c, status in resolved] == ["cancelled", "cancelled"]


def test_create_confirmation_sets_expiry_and_notifies(monkeypatch):
    session = _SessionStub()
    service = tcs.ToolConfirmationService.__new__(tcs.ToolConfirmationService)
    service.db = _DBStub(session)
    notified = []
    monkeypatch.setattr(tcs, "notify_confirmation_required", lambda c: notified.append(c))

    account = SimpleNamespace(id=uuid4())
    confirmation = service.create_confirmation(
        account=account,
        tool_name="os_terminal",
        risk_level="high",
        tool_input={"command": "echo hi"},
        execution_summary="执行命令",
    )

    assert confirmation.status == "pending"
    assert confirmation.expires_at is not None
    expected_min = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=tcs.CONFIRMATION_RETENTION_DAYS - 1)
    assert confirmation.expires_at > expected_min
    assert notified == [confirmation]


def test_scan_task_delegates_to_service(monkeypatch):
    from internal.task import tool_confirmation_tasks

    monkeypatch.setattr(
        tcs.ToolConfirmationService,
        "expire_stale_confirmations",
        lambda self, limit=200: {"expired": 1, "scanned": 3},
    )

    result = tool_confirmation_tasks.scan_stale_confirmations.run()

    assert result == {"expired": 1, "scanned": 3}
