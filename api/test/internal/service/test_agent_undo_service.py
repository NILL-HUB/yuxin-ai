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


class TestRecycleUndoHandlers:
    def _entry(self, action_type="recycle_delete", target_id="7", compensation=None):
        return SimpleNamespace(
            id="e1", account_id="acc-1", action_type=action_type,
            target_type="recycle_bin", target_id=target_id,
            summary="删除了「周报.docx」", status=UNDO_ACTIVE, created_at=None,
            compensation=compensation or {},
        )

    def test_single_delete_restores_recycle_item(self, monkeypatch):
        from internal.service.recycle_bin_service import RecycleBinService

        restored = []
        monkeypatch.setattr(
            RecycleBinService,
            "restore_user_item",
            lambda self, item_id, account_id, **_kw: restored.append((item_id, str(account_id)))
            or SimpleNamespace(id=item_id),
        )
        service = _service()
        entry = self._entry()
        service.get_current = MagicMock(return_value=entry)

        result = service.undo("acc-1", None)

        assert restored == [(7, "acc-1")]
        assert result["ok"] is True
        assert service.update.call_args.kwargs["status"] == UNDO_UNDONE

    def test_device_mismatch_aborts_with_reason(self, monkeypatch):
        from internal.exception import DeviceMismatchException
        from internal.service.recycle_bin_service import RecycleBinService

        monkeypatch.setattr(
            RecycleBinService,
            "restore_user_item",
            lambda self, *_a, **_kw: (_ for _ in ()).throw(
                DeviceMismatchException("删除设备与当前设备不一致")
            ),
        )
        service = _service()
        service.get_current = MagicMock(return_value=self._entry())

        result = service.undo("acc-1", None)

        assert result["ok"] is False
        assert "设备不一致" in result["reason"]
        assert service.update.call_args.kwargs["status"] == UNDO_INVALID

    def test_batch_restore_reports_partial_failure(self, monkeypatch):
        from internal.exception import ValidateErrorException
        from internal.service.recycle_bin_service import RecycleBinService

        calls = []

        def _restore(self, item_id, account_id, **_kw):
            calls.append(item_id)
            if item_id == 2:
                raise ValidateErrorException("该条目已恢复或已销毁，不能重复恢复")
            return SimpleNamespace(id=item_id)

        monkeypatch.setattr(RecycleBinService, "restore_user_item", _restore)
        service = _service()
        entry = self._entry(
            action_type="recycle_delete_batch",
            target_id="1",
            compensation={"kind": "restore_recycle_items", "ids": [1, 2]},
        )
        service.get_current = MagicMock(return_value=entry)

        result = service.undo("acc-1", None)

        assert calls == [1, 2]
        assert result["ok"] is False
        assert "部分恢复" in result["reason"]

    def test_batch_without_ids_is_invalid(self):
        service = _service()
        entry = self._entry(action_type="recycle_delete_batch", compensation={})
        service.get_current = MagicMock(return_value=entry)

        result = service.undo("acc-1", None)

        assert result["ok"] is False
        assert "缺少回收站条目信息" in result["reason"]
