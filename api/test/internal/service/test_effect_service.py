"""Effect 队列：幂等、保序、执行与重试。"""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service.effect_service import (
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SUCCEEDED,
    EffectService,
)


@contextmanager
def _auto_commit():
    yield


def _service():
    service = EffectService.__new__(EffectService)
    service.db = MagicMock()
    service.db.auto_commit.side_effect = _auto_commit
    service.update = MagicMock()
    service.delete = MagicMock()
    service.cleanup = MagicMock(return_value=0)
    service.recover_running = MagicMock(return_value=0)
    return service


class TestEnqueue:
    def test_pending_duplicate_reuses_and_replaces_payload(self):
        service = _service()
        existing = SimpleNamespace(
            status=STATUS_PENDING,
            payload={"old": True},
            order_key="",
            due_at=None,
        )
        service.db.session.query.return_value.filter.return_value.first.return_value = existing
        service.create = MagicMock()

        result = service.enqueue("launch", "k1", {"new": True})

        assert result is existing
        service.update.assert_called_once()
        service.create.assert_not_called()

    def test_new_effect_is_created(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = None
        created = object()
        service.create = MagicMock(return_value=created)

        assert service.enqueue("launch", "k1", {"a": 1}) is created
        service.create.assert_called_once()


class TestDispatch:
    def test_handler_success_marks_succeeded(self):
        service = _service()
        row = SimpleNamespace(
            id="e1",
            kind="launch",
            payload={"schedule_task_id": "t1"},
            status=STATUS_PENDING,
            attempts=0,
            max_attempts=5,
            order_key="",
            created_at=None,
            updated_at=None,
        )
        query = service.db.session.query.return_value
        query.filter.return_value.order_by.return_value.limit.return_value.with_for_update.return_value.all.return_value = [
            row
        ]
        calls = []
        EffectService.register_handler("launch", lambda payload: (STATUS_SUCCEEDED, ""))
        try:
            result = service.dispatch_due()
        finally:
            EffectService._handlers.pop("launch", None)

        assert result["handled"] == 1
        service.update.assert_called_once()
        assert service.update.call_args.kwargs["status"] == STATUS_SUCCEEDED

    def test_handler_failure_retries_then_fails(self):
        service = _service()
        row = SimpleNamespace(
            id="e2",
            kind="launch",
            payload={},
            status=STATUS_PENDING,
            attempts=4,
            max_attempts=5,
            order_key="",
            created_at=None,
            updated_at=None,
        )
        query = service.db.session.query.return_value
        query.filter.return_value.order_by.return_value.limit.return_value.with_for_update.return_value.all.return_value = [
            row
        ]
        EffectService.register_handler(
            "launch", lambda payload: (_ for _ in ()).throw(RuntimeError("boom"))
        )
        try:
            result = service.dispatch_due()
        finally:
            EffectService._handlers.pop("launch", None)

        assert result["failed"] == 1
        assert service.update.call_args.kwargs["status"] == STATUS_FAILED
