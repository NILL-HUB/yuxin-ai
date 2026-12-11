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


def test_notify_resolved_publishes_approvals_signal(monkeypatch):
    """确认/取消/超时后推送 approvals 信号：角标立即收敛，不依赖 30s 轮询。"""
    _patch_notify_env(monkeypatch)
    signals = []
    monkeypatch.setattr(
        "internal.service.realtime_signal_service.publish_realtime_signal",
        lambda account_id, signal, payload=None: signals.append(
            (account_id, signal, payload or {})
        ),
    )
    confirmation = _confirmation()

    tcs.notify_confirmation_resolved(confirmation, status="cancelled")

    assert len(signals) == 1
    _, signal, payload = signals[0]
    assert signal == "approvals"
    assert payload["status"] == "cancelled"
    assert payload["change"] == "resolved"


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

    def first(self):
        # work_item_service.get_by_ref 用 .first()（审批工作项去重）
        return self._rows[0] if self._rows else None

    def scalar(self):
        return None

    def count(self):
        return len(self._rows)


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

    def flush(self):
        # work_item_service.create 会 flush 拿 id
        for value in self.added:
            if getattr(value, "id", None) is None:
                value.id = uuid4()

    def refresh(self, *_a, **_k):
        return None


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

    # purged 为同一次兜底扫描里的留存清理计数（已决议记录超期物理删除）
    assert result == {"expired": 2, "scanned": 2, "purged": 0}
    assert all(kw["status"] == "cancelled" for _row, kw in updates)
    assert all("审批超时自动取消" in kw["reason"] for _row, kw in updates)
    assert [status for _c, status in resolved] == ["cancelled", "cancelled"]


def test_create_confirmation_sets_expiry_and_notifies(monkeypatch):
    session = _SessionStub()
    service = tcs.ToolConfirmationService.__new__(tcs.ToolConfirmationService)
    service.db = _DBStub(session)
    # 审批提醒已改为「入队 EffectService 异步投递」（不再同步调 notify_confirmation_required）
    enqueued = []
    monkeypatch.setattr(
        tcs.EffectService,
        "enqueue",
        lambda self, kind, key, payload, **kw: enqueued.append((kind, key, payload)),
    )
    # 审批工作项是 create_confirmation 的副作用（内部 try/except 吞错），
    # 本用例验证的是「过期时间 + 通知」；隔离它避免为了 fake session 不断补桩。
    monkeypatch.setattr(
        tcs.ToolConfirmationService, "_attach_work_item", lambda self, *a, **k: None
    )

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
    assert len(enqueued) == 1
    kind, key, payload = enqueued[0]
    assert key == f"tool-confirmation:{confirmation.id}:notify"
    assert payload["confirmation_id"] == str(confirmation.id)


def test_scan_task_delegates_to_service(monkeypatch):
    from internal.task import tool_confirmation_tasks

    monkeypatch.setattr(
        tcs.ToolConfirmationService,
        "expire_stale_confirmations",
        lambda self, limit=200: {"expired": 1, "scanned": 3},
    )

    result = tool_confirmation_tasks.scan_stale_confirmations.run()

    assert result == {"expired": 1, "scanned": 3}


def _patch_mark_session(monkeypatch, confirmation):
    """替身：mark_confirmation_suspended 的 app_session_scope + sync_auto_commit。"""
    from internal.extension.database_extension import db

    @contextmanager
    def _fake_app_session_scope():
        yield None

    @contextmanager
    def _fake_auto_commit():
        class _Query:
            def filter_by(self, **_kwargs):
                return self

            def one_or_none(self):
                return confirmation

        yield SimpleNamespace(query=lambda _model: _Query())

    monkeypatch.setattr("internal.lib.runtime_context.app_session_scope", _fake_app_session_scope)
    monkeypatch.setattr(db, "sync_auto_commit", _fake_auto_commit)


def test_mark_confirmation_suspended_sets_flag_and_keeps_context(monkeypatch):
    confirmation = _confirmation(
        status="pending",
        resume_context={"suspended": False, "thread_id": "conv:abc", "user_query": "改配置"},
    )
    _patch_mark_session(monkeypatch, confirmation)

    latest = tcs.mark_confirmation_suspended(str(confirmation.id))

    assert latest == "suspended"
    assert confirmation.resume_context["suspended"] is True
    # 上下文沿用创建时的值，不被空参覆盖
    assert confirmation.resume_context["thread_id"] == "conv:abc"
    assert confirmation.resume_context["user_query"] == "改配置"


def test_mark_confirmation_suspended_overrides_blank_fields_only(monkeypatch):
    confirmation = _confirmation(
        status="pending",
        resume_context={"suspended": False, "thread_id": "", "user_query": ""},
    )
    _patch_mark_session(monkeypatch, confirmation)

    latest = tcs.mark_confirmation_suspended(
        str(confirmation.id), thread_id="conv:new", user_query="发邮件"
    )

    assert latest == "suspended"
    assert confirmation.resume_context["thread_id"] == "conv:new"
    assert confirmation.resume_context["user_query"] == "发邮件"


def test_mark_confirmation_suspended_returns_latest_status_when_already_decided(monkeypatch):
    """末次竞态：窗口耗尽的瞬间用户已确认——不得再挂起（否则重复执行风险）。"""
    confirmation = _confirmation(
        status="confirmed",
        resume_context={"suspended": False, "thread_id": "", "user_query": ""},
    )
    _patch_mark_session(monkeypatch, confirmation)

    latest = tcs.mark_confirmation_suspended(str(confirmation.id), thread_id="conv:x")

    assert latest == "confirmed"
    assert confirmation.resume_context["suspended"] is False


def test_mark_confirmation_suspended_returns_empty_when_record_missing(monkeypatch):
    _patch_mark_session(monkeypatch, None)

    assert tcs.mark_confirmation_suspended(str(uuid4())) == ""
