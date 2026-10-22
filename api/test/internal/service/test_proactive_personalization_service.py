"""N3 智能调节：活跃时段推断与档位自适应（按周衰减加权）。"""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from internal.service.proactive_personalization_service import (
    ProactivePersonalizationService,
)


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


def _day(days_ago=1):
    return (_now() - timedelta(days=days_ago)).date()


def _service():
    service = ProactivePersonalizationService.__new__(ProactivePersonalizationService)
    service.db = MagicMock()
    return service


class TestProfileActiveHours:
    def test_infers_quiet_window_from_activity(self):
        service = _service()
        # 9-22 点活跃（每小时 2 次，共 28 条），非活跃 23-8
        service.db.session.execute.return_value.fetchall.return_value = [
            (_day(1), hour, 2) for hour in range(9, 23)
        ]
        assert service.profile_active_hours("a") == (23, 9)

    def test_insufficient_samples_returns_none(self):
        service = _service()
        service.db.session.execute.return_value.fetchall.return_value = [
            (_day(1), 10, 1),
            (_day(1), 11, 1),
        ]
        assert service.profile_active_hours("a") is None

    def test_irregular_schedule_returns_none(self):
        service = _service()
        # 每小时都有活动 → 找不到 >=4 小时的连续静默窗口
        service.db.session.execute.return_value.fetchall.return_value = [
            (_day(1), hour, 1) for hour in range(24)
        ]
        assert service.profile_active_hours("a") is None


class TestAdjustLevel:
    def test_two_not_useful_downgrades_one_level(self):
        service = _service()
        decision = MagicMock()
        decision.get_level.return_value = "autonomous"
        service._decision_service = lambda: decision
        service.db.session.execute.return_value.fetchall.return_value = [
            ("not_useful", _now()),
            ("not_useful", _now()),
        ]

        assert service.adjust_level("a") == "opportunities"
        decision.set_level.assert_called_once_with("a", "opportunities")

    def test_three_useful_upgrades_one_level(self):
        service = _service()
        decision = MagicMock()
        decision.get_level.return_value = "results_only"
        service._decision_service = lambda: decision
        service.db.session.execute.return_value.fetchall.return_value = [
            ("useful", _now()),
            ("useful", _now()),
        ]

        assert service.adjust_level("a") == "opportunities"
        decision.set_level.assert_called_once_with("a", "opportunities")

    def test_no_feedback_keeps_level(self):
        service = _service()
        decision = MagicMock()
        decision.get_level.return_value = "results_only"
        service._decision_service = lambda: decision
        service.db.session.execute.return_value.fetchall.return_value = []

        assert service.adjust_level("a") == "results_only"
        decision.set_level.assert_not_called()


class TestWeeklyDecay:
    def test_old_feedback_has_lower_weight(self):
        service = _service()
        decision = MagicMock()
        decision.get_level.return_value = "opportunities"
        service._decision_service = lambda: decision
        service.db.session.execute.return_value.fetchall.return_value = [
            ("not_useful", _now() - timedelta(days=30)),
            ("not_useful", _now() - timedelta(days=30)),
        ]

        # 30 天前的两次没用经过衰减后不足阈值，不降档
        assert service.adjust_level("a") == "opportunities"
        decision.set_level.assert_not_called()

    def test_recent_feedback_dominates(self):
        service = _service()
        decision = MagicMock()
        decision.get_level.return_value = "opportunities"
        service._decision_service = lambda: decision
        service.db.session.execute.return_value.fetchall.return_value = [
            ("not_useful", _now()),
            ("not_useful", _now()),
        ]

        assert service.adjust_level("a") == "results_only"


class TestAutoAdjust:
    def test_disabled_should_not_write(self):
        service = _service()
        service.get_auto_adjust = MagicMock(return_value=False)
        decision = MagicMock()
        service._decision_service = lambda: decision

        result = service.auto_adjust("a")

        assert result["adjusted"] is False
        decision.set_quiet_hours.assert_not_called()
