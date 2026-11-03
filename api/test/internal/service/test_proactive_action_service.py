"""预执行：准备方案与确认后执行。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service.proactive_action_service import (
    ACTION_SCHEDULE_REENABLE,
    ProactiveActionService,
)


def _service():
    service = ProactiveActionService.__new__(ProactiveActionService)
    service.db = MagicMock()
    service.update = MagicMock()
    return service


class TestPrepare:
    def test_disabled_task_creates_pending_action(self, monkeypatch):
        import internal.service.proactive_action_service as mod

        calls = []

        class _ConfirmationService:
            def __init__(self, **kwargs):
                pass

            def create_confirmation(self, **kwargs):
                calls.append(kwargs)
                return "created"

        monkeypatch.setattr(mod, "ToolConfirmationService", _ConfirmationService)
        service = _service()
        task = SimpleNamespace(id="t1", enabled=False, name="日报")
        service.db.session.query.return_value.filter.return_value.first.side_effect = [
            task,
            None,
        ]

        result = service.prepare_schedule_reenable("a", "t1", "f1")

        assert result == "created"
        kwargs = calls[0]
        assert kwargs["tool_name"] == "proactive_action"
        assert kwargs["tool_input"]["action_type"] == ACTION_SCHEDULE_REENABLE
        assert kwargs["tool_input"]["task_id"] == "t1"
        assert kwargs["source"] == "proactive"

    def test_enabled_task_returns_none(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = (
            SimpleNamespace(id="t1", enabled=True, name="日报")
        )

        assert service.prepare_schedule_reenable("a", "t1") is None

    def test_existing_pending_action_is_reused(self):
        service = _service()
        task = SimpleNamespace(id="t1", enabled=False, name="日报")
        existing = object()
        service.db.session.query.return_value.filter.return_value.first.side_effect = [
            task,
            existing,
        ]

        assert service.prepare_schedule_reenable("a", "t1") is existing


class TestExecute:
    def test_reenable_enables_task(self):
        service = _service()
        task = SimpleNamespace(id="t1", enabled=False, name="日报")
        service.db.session.query.return_value.filter.return_value.first.return_value = task
        confirmation = SimpleNamespace(
            owner_account_id="a",
            tool_input={"action_type": ACTION_SCHEDULE_REENABLE, "task_id": "t1"},
        )

        service.execute(confirmation)

        assert service.update.call_count == 2
        task_update = service.update.call_args_list[0]
        assert task_update.args[0] is task
        assert task_update.kwargs["enabled"] is True
        assert task_update.kwargs["status"] == "active"


class TestRetryAction:
    def test_prepare_retry_changes_action_type(self):
        service = _service()
        confirmation = SimpleNamespace(tool_input={"task_id": "t1"})
        service.prepare_schedule_reenable = MagicMock(return_value=confirmation)

        result = service.prepare_schedule_retry("a", "t1")

        assert result is confirmation
        kwargs = service.update.call_args.kwargs
        assert kwargs["tool_input"]["action_type"] == "schedule_retry"
        assert "立即运行" in kwargs["reason"]

    def test_execute_retry_enables_and_dispatches(self, monkeypatch):
        import internal.service.proactive_action_service as mod

        calls = []

        class _EffectService:
            def __init__(self, **kwargs):
                pass

            def enqueue(self, kind, dedupe_key, payload, **kwargs):
                calls.append((kind, dedupe_key, payload))

        monkeypatch.setattr(mod, "EffectService", _EffectService)
        service = _service()
        task = SimpleNamespace(id="t1", name="日报")
        service.db.session.query.return_value.filter.return_value.first.return_value = task
        confirmation = SimpleNamespace(
            id="c1",
            owner_account_id="a",
            tool_input={"action_type": "schedule_retry", "task_id": "t1"},
        )

        service.execute(confirmation)

        assert calls[0][2]["schedule_task_id"] == "t1"
        assert service.update.call_args_list[0].kwargs["enabled"] is True
        assert "立即执行" in service.update.call_args_list[1].kwargs["execution_summary"]
