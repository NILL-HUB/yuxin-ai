"""B-7 单槽撤销：覆盖、状态机与补偿执行。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from internal.exception import NotFoundException
from internal.service.agent_undo_service import (
    UNDO_ACTIVE,
    UNDO_INVALID,
    UNDO_SUPERSEDED,
    UNDO_UNDONE,
    AgentUndoService,
)


def _service():
    service = AgentUndoService.__new__(AgentUndoService)
    service.db = MagicMock()
    service.create = MagicMock(side_effect=lambda model, **kwargs: SimpleNamespace(id="e1", created_at=None, **kwargs))
    service.update = MagicMock()
    return service


def test_supersede_current_marks_active_rows():
    service = _service()
    service.db.session.query.return_value.filter.return_value.update.return_value = 1

    assert service.supersede_current("a", None) == 1
    service.db.session.commit.assert_called_once()


def test_register_reversible_supersedes_previous_slot():
    service = _service()
    service.supersede_current = MagicMock(return_value=1)

    entry = service.register(
        "a", action_type="schedule_reenable", summary="已重新启用任务",
        before_snapshot={"enabled": False},
    )

    service.supersede_current.assert_called_once()
    assert entry.status == UNDO_ACTIVE
    assert entry.before_snapshot == {"enabled": False}


def test_register_irreversible_does_not_take_slot():
    service = _service()
    service.supersede_current = MagicMock()

    entry = service.register(
        "a", action_type="send_email", summary="已发送", reversible=False,
    )

    service.supersede_current.assert_not_called()
    assert entry.status == "irreversible"


def test_undo_without_entry_raises_not_found():
    service = _service()
    service.get_current = MagicMock(return_value=None)

    with pytest.raises(NotFoundException):
        service.undo("a", None)


def test_undo_runs_handler_and_marks_undone(monkeypatch):
    service = _service()
    entry = SimpleNamespace(
        id="e1", action_type="demo", target_type="t", target_id="1",
        summary="s", status=UNDO_ACTIVE, created_at=None, account_id="a",
    )
    service.get_current = MagicMock(return_value=entry)
    handlers = {"demo": lambda self, item: (True, "已恢复")}
    monkeypatch.setattr(AgentUndoService, "_HANDLERS", handlers)

    result = service.undo("a", None)

    assert result["ok"] is True
    assert service.update.call_args.args[0] is entry
    assert service.update.call_args.kwargs["status"] == UNDO_UNDONE


def test_undo_handler_failure_marks_invalid(monkeypatch):
    service = _service()
    entry = SimpleNamespace(
        id="e1", action_type="demo", target_type="t", target_id="1",
        summary="s", status=UNDO_ACTIVE, created_at=None, account_id="a",
    )
    service.get_current = MagicMock(return_value=entry)
    monkeypatch.setattr(
        AgentUndoService, "_HANDLERS", {"demo": lambda self, item: (False, "目标已不存在")}
    )

    result = service.undo("a", None)

    assert result["ok"] is False
    assert result["reason"] == "目标已不存在"
    assert service.update.call_args.kwargs["status"] == UNDO_INVALID


def test_unknown_action_type_is_invalid():
    service = _service()
    entry = SimpleNamespace(
        id="e1", action_type="no_handler", target_type="t", target_id="1",
        summary="s", status=UNDO_ACTIVE, created_at=None, account_id="a",
    )
    service.get_current = MagicMock(return_value=entry)

    result = service.undo("a", None)

    assert result["ok"] is False
    assert "不支持自动撤销" in result["reason"]


def test_get_current_without_conversation_returns_latest_active():
    service = _service()
    query = service.db.session.query.return_value.filter.return_value
    query.order_by.return_value.first.return_value = "entry"

    assert service.get_current("a", None) == "entry"
