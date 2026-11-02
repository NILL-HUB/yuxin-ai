"""P1-7 长期目标服务与停滞事件。"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from internal.exception import FailException
from internal.service.proactive_event_service import ProactiveEventService
from internal.service.user_goal_service import UserGoalService


def _goal_service():
    service = UserGoalService.__new__(UserGoalService)
    service.db = MagicMock()
    # 默认无同标题活跃目标（去重查询返回 None）
    service.db.session.query.return_value.filter.return_value.first.return_value = None
    service.create = MagicMock(return_value=SimpleNamespace(id="g1", title="目标"))
    service.update = MagicMock()
    service.get_owned = MagicMock(
        return_value=SimpleNamespace(id="g1", title="目标", description="", last_progress_at=None)
    )
    return service


class TestUserGoal:
    def test_title_is_required(self):
        with pytest.raises(FailException):
            _goal_service().create_goal("a", "   ")

    def test_create_sets_active_and_progress(self):
        service = _goal_service()
        service.create_goal("a", "把小红书做到 1 万粉", "半年内")
        kwargs = service.create.call_args.kwargs
        assert kwargs["status"] == "active"
        assert kwargs["last_progress_at"] is not None
        assert kwargs["title"] == "把小红书做到 1 万粉"

    def test_duplicate_active_goal_returns_existing(self):
        service = _goal_service()
        existing = SimpleNamespace(id="g-existing", title="把小红书做到 1 万粉")
        service.db.session.query.return_value.filter.return_value.first.return_value = existing

        result = service.create_goal("a", "把小红书做到 1 万粉")

        assert result is existing
        service.create.assert_not_called()

    def test_invalid_status_rejected(self):
        with pytest.raises(FailException):
            _goal_service().set_status("a", "g1", "unknown")

    def test_update_progress_appends_note(self):
        service = _goal_service()
        goal = SimpleNamespace(
            id="g1", title="目标", description="旧说明", last_progress_at=None
        )
        service.get_owned = MagicMock(return_value=goal)

        service.update_progress("a", "g1", "已发布 3 条")

        kwargs = service.update.call_args.kwargs
        assert "已发布 3 条" in kwargs["description"]
        assert kwargs["last_progress_at"] is not None


class TestStalledEvent:
    def test_stalled_goal_publishes_once(self, monkeypatch):
        import internal.service.proactive_event_service as mod

        goal = SimpleNamespace(
            id="g1",
            title="把小红书做到 1 万粉",
            last_progress_at=None,
            created_at=datetime(2026, 10, 1, 9, 0),
        )
        fake_goal_service = MagicMock()
        fake_goal_service.find_stalled.return_value = [goal]
        monkeypatch.setattr(mod, "UserGoalService", lambda **kwargs: fake_goal_service)

        service = ProactiveEventService.__new__(ProactiveEventService)
        service.db = MagicMock()
        service.ingest = MagicMock(return_value={"id": "x", "action": "confirm"})

        results = service.check_stalled_goals("a", days=7)

        assert len(results) == 1
        event = service.ingest.call_args.args[0]
        assert event.source_type == "goal"
        assert event.source_id.startswith("goal-stalled:g1:")
        assert "1 万粉" in event.title


class TestGoalContext:
    def test_build_context_renders_active_goals(self):
        service = _goal_service()
        service.list_goals = MagicMock(
            return_value=[
                SimpleNamespace(
                    title="把小红书做到 1 万粉",
                    last_progress_at=None,
                    created_at=datetime(2026, 10, 1, 9, 0),
                )
            ]
        )

        text = service.build_context("a")

        assert "用户长期目标" in text
        assert "把小红书做到 1 万粉" in text
        assert "2026-10-01" in text

    def test_build_context_empty_when_no_goals(self):
        service = _goal_service()
        service.list_goals = MagicMock(return_value=[])

        assert service.build_context("a") == ""


class TestGoalDetail:
    def test_parse_progress_extracts_timeline(self):
        service = _goal_service()
        goal = SimpleNamespace(description="旧说明\n[2026-10-20] 发布 3 条\n[2026-10-22] 复盘数据")

        entries = service.parse_progress(goal)

        assert entries == [
            {"date": "2026-10-20", "note": "发布 3 条"},
            {"date": "2026-10-22", "note": "复盘数据"},
        ]

    def test_get_detail_returns_goal_and_progress(self):
        service = _goal_service()
        goal = SimpleNamespace(description="[2026-10-22] 一条进展")
        service.get_owned = MagicMock(return_value=goal)

        detail = service.get_detail("a", "g1")

        assert detail["goal"] is goal
        assert detail["progress"] == [{"date": "2026-10-22", "note": "一条进展"}]
