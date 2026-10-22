"""N2 主动性决策内核单元测试。"""

from unittest.mock import MagicMock

import pytest

from internal.exception import FailException
from internal.service.proactive_decision_service import (
    ACTION_CONFIRM,
    ACTION_EXECUTE,
    ACTION_FEED,
    ACTION_SILENT,
    ProactiveCandidate,
    ProactiveDecisionService,
)


def _service(level="results_only", remaining=5):
    service = ProactiveDecisionService.__new__(ProactiveDecisionService)
    service.db = MagicMock()
    service.get_level = MagicMock(return_value=level)
    service.get_quiet_hours = MagicMock(return_value=(22, 8))
    service._remaining_budget = MagicMock(return_value=remaining)
    return service


class TestDecide:
    def test_results_only_reports_results(self):
        decision = _service().decide(
            "a", ProactiveCandidate(kind="schedule_result", is_result=True)
        )
        assert decision.action == ACTION_FEED

    def test_results_only_stays_silent_on_opportunities(self):
        decision = _service().decide(
            "a", ProactiveCandidate(kind="insight", confidence=0.99)
        )
        assert decision.action == ACTION_SILENT

    def test_opportunities_reports_high_confidence(self):
        decision = _service("opportunities").decide(
            "a", ProactiveCandidate(kind="insight", confidence=0.8)
        )
        assert decision.action == ACTION_FEED

    def test_opportunities_stays_silent_on_low_confidence(self):
        decision = _service("opportunities").decide(
            "a", ProactiveCandidate(kind="insight", confidence=0.3)
        )
        assert decision.action == ACTION_SILENT

    def test_autonomous_executes_safe_high_confidence(self):
        from datetime import datetime

        decision = _service("autonomous").decide(
            "a",
            ProactiveCandidate(kind="insight", confidence=0.8, risk="safe"),
            local_now=datetime(2026, 10, 21, 12, 0),
        )
        assert decision.action == ACTION_EXECUTE

    def test_autonomous_still_confirms_high_risk(self):
        decision = _service("autonomous").decide(
            "a",
            ProactiveCandidate(
                kind="insight", confidence=0.99, risk="high", requires_action=True
            ),
        )
        assert decision.action == ACTION_CONFIRM

    def test_budget_exhausted_is_silent(self):
        decision = _service("autonomous", remaining=0).decide(
            "a", ProactiveCandidate(kind="insight", confidence=0.9, is_result=True)
        )
        assert decision.action == ACTION_SILENT
        assert decision.budget_remaining == 0


class TestSetLevel:
    def test_invalid_level_should_raise(self):
        service = ProactiveDecisionService.__new__(ProactiveDecisionService)
        service.db = MagicMock()
        with pytest.raises(FailException):
            service.set_level("a", "unlimited")


class TestQuietHours:
    def test_autonomous_execute_is_downgraded_at_night(self):
        from datetime import datetime

        decision = _service("autonomous").decide(
            "a",
            ProactiveCandidate(kind="insight", confidence=0.9, risk="safe"),
            local_now=datetime(2026, 10, 21, 23, 0),
        )
        assert decision.action == ACTION_FEED
        assert "静默时段" in decision.reason

    def test_autonomous_execute_is_allowed_at_daytime(self):
        from datetime import datetime

        decision = _service("autonomous").decide(
            "a",
            ProactiveCandidate(kind="insight", confidence=0.9, risk="safe"),
            local_now=datetime(2026, 10, 21, 12, 0),
        )
        assert decision.action == ACTION_EXECUTE

    def test_quiet_hours_boundaries(self):
        from datetime import datetime

        assert ProactiveDecisionService._in_quiet_hours(datetime(2026, 10, 21, 22, 0), 22, 8)
        assert ProactiveDecisionService._in_quiet_hours(datetime(2026, 10, 21, 7, 59), 22, 8)
        assert not ProactiveDecisionService._in_quiet_hours(datetime(2026, 10, 21, 8, 0), 22, 8)
        assert not ProactiveDecisionService._in_quiet_hours(datetime(2026, 10, 21, 12, 0), 22, 8)
