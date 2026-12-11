from contextlib import contextmanager
import json
import importlib
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import ForbiddenException, NotFoundException
from internal.service.tool_confirmation_service import ToolConfirmationService


class _QueryStub:
    def __init__(self, *, one_or_none_result=None):
        self._one_or_none_result = one_or_none_result

    def filter(self, *_args, **_kwargs):
        return self

    def filter_by(self, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none_result


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])
        self._last = self._queries[-1] if self._queries else None

    def query(self, *_args, **_kwargs):
        if self._queries:
            self._last = self._queries.pop(0)
            return self._last
        # 序列耗尽后重复最后一次结果：贴近真实 DB 语义（同一行可重复查询）。
        # 兼容「写方法 auto_commit 后重新查询」的调用路径（2026-10-11 修复：confirm/cancel
        # 提交后重查拿 attached 实例，避免路由层序列化 DetachedInstanceError → HTTP 500）。
        return self._last or _QueryStub()


@contextmanager
def _auto_commit():
    yield


def _fake_db(session):
    return SimpleNamespace(session=session, auto_commit=lambda: _auto_commit())


def test_create_confirmation_should_start_pending(monkeypatch):
    account_id = uuid4()
    service = ToolConfirmationService(db=_fake_db(_SessionStub()))
    monkeypatch.setattr(service, "create", lambda _model, **kwargs: SimpleNamespace(id=uuid4(), **kwargs))

    result = service.create_confirmation(
        account=SimpleNamespace(id=account_id),
        tool_name="delete_user",
        risk_level="high",
        tool_input={"user_id": "u1"},
        spent_credits=12,
    )

    assert result.owner_account_id == account_id
    assert result.status == "pending"
    assert result.tool_name == "delete_user"
    assert result.spent_credits == 12


def test_create_confirmation_publishes_approvals_signal(monkeypatch):
    """新待办落库即推送 approvals 信号（即使 notify=False），侧栏角标不等轮询。"""
    account_id = uuid4()
    service = ToolConfirmationService(db=_fake_db(_SessionStub()))
    monkeypatch.setattr(service, "create", lambda _model, **kwargs: SimpleNamespace(id=uuid4(), **kwargs))
    monkeypatch.setattr(service, "_attach_work_item", lambda *args, **kwargs: None)
    signals = []
    monkeypatch.setattr(
        "internal.service.realtime_signal_service.publish_realtime_signal",
        lambda owner_id, signal, payload=None: signals.append(
            (owner_id, signal, payload or {})
        ),
    )

    result = service.create_confirmation(
        account=SimpleNamespace(id=account_id),
        tool_name="delete_user",
        risk_level="high",
        tool_input={"user_id": "u1"},
        notify=False,
    )

    assert len(signals) == 1
    owner_id, signal, payload = signals[0]
    assert owner_id == account_id
    assert signal == "approvals"
    assert payload["confirmation_id"] == str(result.id)
    assert payload["change"] == "created"


def test_confirm_and_cancel_should_only_allow_owner():
    account_id = uuid4()
    confirmation = SimpleNamespace(
        id=uuid4(), owner_account_id=account_id, status="pending", tool_name="delete_user"
    )
    service = ToolConfirmationService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=confirmation)]))
    )

    assert service.confirm(confirmation.id, SimpleNamespace(id=account_id)).status == "confirmed"

    with pytest.raises(NotFoundException):
        service.cancel(confirmation.id, SimpleNamespace(id=uuid4()))


class _AuditRecorder:
    def __init__(self):
        self.calls = []

    def record(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(id=uuid4())


def test_create_confirmation_should_store_extended_fields(monkeypatch):
    account_id = uuid4()
    service = ToolConfirmationService(db=_fake_db(_SessionStub()))
    captured = {}

    def fake_create(_model, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(id=uuid4(), **kwargs)

    monkeypatch.setattr(service, "create", fake_create)

    result = service.create_confirmation(
        account=SimpleNamespace(id=account_id),
        tool_name="execute_sql",
        risk_level="high",
        tool_input={"sql": "DELETE FROM users"},
        spent_credits=8,
        target_system="mysql",
        target_environment="production",
        execution_summary="删除用户记录",
        impact_scope="生产库用户表",
        rollback_strategy="通过 binlog 回放恢复",
        audit_hint="手动提示",
    )

    assert captured["target_system"] == "mysql"
    assert captured["target_environment"] == "production"
    assert captured["execution_summary"] == "删除用户记录"
    assert captured["impact_scope"] == "生产库用户表"
    assert captured["rollback_strategy"] == "通过 binlog 回放恢复"
    assert captured["audit_hint"] == "手动提示"
    assert result.target_system == "mysql"
    assert result.target_environment == "production"


def test_create_confirmation_should_auto_set_audit_hint_for_high_risk(monkeypatch):
    account_id = uuid4()
    service = ToolConfirmationService(db=_fake_db(_SessionStub()))
    captured = {}

    def fake_create(_model, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(id=uuid4(), **kwargs)

    monkeypatch.setattr(service, "create", fake_create)

    service.create_confirmation(
        account=SimpleNamespace(id=account_id),
        tool_name="delete_user",
        risk_level="high",
        tool_input={"user_id": "u1"},
    )

    assert (
        captured["audit_hint"]
        == "操作已生效或可能已生效，请检查目标系统状态"
    )


def test_create_confirmation_should_auto_set_audit_hint_for_write_keywords(monkeypatch):
    account_id = uuid4()
    service = ToolConfirmationService(db=_fake_db(_SessionStub()))
    captured = {}

    def fake_create(_model, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(id=uuid4(), **kwargs)

    monkeypatch.setattr(service, "create", fake_create)

    service.create_confirmation(
        account=SimpleNamespace(id=account_id),
        tool_name="run_job",
        risk_level="medium",
        tool_input={"command": "delete cache entries"},
    )

    assert (
        captured["audit_hint"]
        == "操作已生效或可能已生效，请检查目标系统状态"
    )


def test_create_confirmation_should_keep_empty_audit_hint_for_safe_read(monkeypatch):
    account_id = uuid4()
    service = ToolConfirmationService(db=_fake_db(_SessionStub()))
    captured = {}

    def fake_create(_model, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(id=uuid4(), **kwargs)

    monkeypatch.setattr(service, "create", fake_create)

    service.create_confirmation(
        account=SimpleNamespace(id=account_id),
        tool_name="search_docs",
        risk_level="medium",
        tool_input={"query": "phase 11 overview"},
    )

    assert captured["audit_hint"] == ""


def test_confirm_should_record_audit_with_approved_decision():
    account_id = uuid4()
    confirmation = SimpleNamespace(
        id=uuid4(),
        owner_account_id=account_id,
        status="pending",
        tool_name="delete_user",
        risk_level="high",
        tool_input={"user_id": "u1"},
    )
    recorder = _AuditRecorder()
    service = ToolConfirmationService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=confirmation)])),
        tool_invocation_audit_service=recorder,
    )

    result = service.confirm(confirmation.id, SimpleNamespace(id=account_id))

    assert result.status == "confirmed"
    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert call["action"] == "confirm"
    assert call["decision"] == "approved"
    assert call["tool_name"] == "delete_user"
    assert call["risk_level"] == "high"
    assert call["account_id"] == str(account_id)
    assert call["input_data"] == {"user_id": "u1"}
    assert call["commit"] is False


def test_cancel_should_record_audit_with_cancelled_decision():
    account_id = uuid4()
    confirmation = SimpleNamespace(
        id=uuid4(),
        owner_account_id=account_id,
        status="pending",
        tool_name="delete_user",
        risk_level="high",
        tool_input={"user_id": "u1"},
    )
    recorder = _AuditRecorder()
    service = ToolConfirmationService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=confirmation)])),
        tool_invocation_audit_service=recorder,
    )

    result = service.cancel(confirmation.id, SimpleNamespace(id=account_id))

    assert result.status == "cancelled"
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["action"] == "cancel"
    assert recorder.calls[0]["decision"] == "cancelled"
    assert recorder.calls[0]["tool_name"] == "delete_user"


def test_confirm_run_os_task_should_mark_confirmed_and_leave_apply_to_waiting_agent():
    account_id = uuid4()
    confirmation = SimpleNamespace(
        id=uuid4(),
        owner_account_id=account_id,
        status="pending",
        tool_name="run_os_task",
        risk_level="high",
        tool_input={
            "task": "清理 C 盘垃圾",
            "approval_token": "token-123",
        },
        execution_summary="预览计划",
    )
    recorder = _AuditRecorder()
    service = ToolConfirmationService(
        db=_fake_db(_SessionStub([_QueryStub(one_or_none_result=confirmation)])),
        tool_invocation_audit_service=recorder,
    )

    result = service.confirm(confirmation.id, SimpleNamespace(id=account_id))

    assert result.status == "confirmed"
    assert confirmation.status == "confirmed"
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["decision"] == "approved"


def test_confirm_should_refetch_after_commit_for_serializable_return():
    """回归（2026-10-11）：confirm/cancel 在 auto_commit 后必须重新查询。

    背景：auto_commit 归还 session 后原对象属性过期脱管，路由层序列化访问属性抛
    DetachedInstanceError（业务已写入但 HTTP 500）。修复 = 提交后重查返回 attached 实例。
    本用例断言返回的是「重新查询」的实例，而非提交前的脱管对象。
    """
    account_id = uuid4()
    cid = uuid4()
    original = SimpleNamespace(id=cid, owner_account_id=account_id, status="pending", tool_name="delete_user")
    refreshed = SimpleNamespace(id=cid, owner_account_id=account_id, status="confirmed", tool_name="delete_user")
    session = _SessionStub([
        _QueryStub(one_or_none_result=original),
        _QueryStub(one_or_none_result=refreshed),
    ])
    service = ToolConfirmationService(db=_fake_db(session))

    result = service.confirm(cid, SimpleNamespace(id=account_id))

    assert result is refreshed
    assert result.status == "confirmed"


def test_cancel_should_refetch_after_commit_for_serializable_return():
    """回归（2026-10-11）：cancel 同样需在提交后重查（同上）。"""
    account_id = uuid4()
    cid = uuid4()
    original = SimpleNamespace(id=cid, owner_account_id=account_id, status="pending", tool_name="delete_user")
    refreshed = SimpleNamespace(id=cid, owner_account_id=account_id, status="cancelled")
    session = _SessionStub([
        _QueryStub(one_or_none_result=original),
        _QueryStub(one_or_none_result=refreshed),
    ])
    service = ToolConfirmationService(db=_fake_db(session))

    result = service.cancel(cid, SimpleNamespace(id=account_id))

    assert result is refreshed
    assert result.status == "cancelled"


class _DeleteQueryStub:
    """记录 delete 调用并返回受影响行数的查询替身（用于留存清理用例）。"""

    def __init__(self, deleted: int):
        self._deleted = deleted
        self.filtered = False

    def filter(self, *_args, **_kwargs):
        self.filtered = True
        return self

    def delete(self, **_kwargs):
        return self._deleted


class _DeleteSessionStub:
    def __init__(self, deleted: int):
        self.query_stub = _DeleteQueryStub(deleted)
        self.committed = 0

    def query(self, *_args, **_kwargs):
        return self.query_stub

    def commit(self):
        self.committed += 1

    def rollback(self):
        pass


def test_purge_resolved_history_deletes_old_records():
    """超期已决议记录必须物理清理。

    历史缺陷：兜底扫描只取消「到期未决」的 pending，**已决议记录永不删除**——
    审批中心无限累积（实测残留 8 月的老记录，用户反馈「很杂乱」）。决议留痕在
    审计表（tool_invocation_audit），清理不丢审计。
    """
    session = _DeleteSessionStub(deleted=12)
    service = ToolConfirmationService(db=SimpleNamespace(session=session))

    purged = service._purge_resolved_history()

    assert purged == 12
    assert session.query_stub.filtered is True
    assert session.committed == 1


def test_purge_resolved_history_swallows_errors():
    """清理失败不得影响兜底扫描主流程（只记日志并回滚）。"""

    class _BoomSession(_DeleteSessionStub):
        def query(self, *_args, **_kwargs):
            raise RuntimeError("db down")

    session = _BoomSession(deleted=0)
    service = ToolConfirmationService(db=SimpleNamespace(session=session))

    assert service._purge_resolved_history() == 0


def test_retention_window_constant_is_documented():
    from internal.service.tool_confirmation_service import (
        CONFIRMATION_HISTORY_RETENTION_DAYS,
        CONFIRMATION_RETENTION_DAYS,
    )

    # 待决有效期与已决议展示留存是两个不同语义，必须都显式定义
    assert CONFIRMATION_RETENTION_DAYS == 7
    assert CONFIRMATION_HISTORY_RETENTION_DAYS == 30
