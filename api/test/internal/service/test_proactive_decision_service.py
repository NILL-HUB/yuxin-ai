"""N2 主动性决策内核单元测试。"""

from unittest.mock import MagicMock

import pytest

from internal.exception import FailException
from internal.service.proactive_decision_service import (
    ACTION_CONFIRM,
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

    def test_ambiguous_opportunity_requests_assessment(self):
        decision = _service("opportunities").decide(
            "a", ProactiveCandidate(kind="insight", confidence=0.4)
        )
        assert decision.action == ACTION_SILENT
        assert decision.needs_assessment is True

    def test_autonomous_downgrades_execute_to_confirm(self):
        """没有通用执行器时不得承诺「先做后报」，统一降级为确认。"""
        from datetime import datetime

        decision = _service("autonomous").decide(
            "a",
            ProactiveCandidate(kind="insight", confidence=0.8, risk="safe"),
            local_now=datetime(2026, 10, 21, 12, 0),
        )
        assert decision.action == ACTION_CONFIRM
        assert "确认" in decision.reason

    def test_autonomous_still_confirms_high_risk(self):
        decision = _service("autonomous").decide(
            "a",
            ProactiveCandidate(
                kind="insight", confidence=0.99, risk="high", requires_action=True
            ),
        )
        assert decision.action == ACTION_CONFIRM

    def test_results_bypass_exhausted_budget(self):
        """用户交代的结果不能被主动提醒预算静默。"""
        decision = _service("results_only", remaining=0).decide(
            "a", ProactiveCandidate(kind="schedule_result", is_result=True)
        )
        assert decision.action == ACTION_FEED
        assert decision.budget_remaining == 0

    def test_required_action_bypasses_exhausted_budget(self):
        """需用户决策的动作（资金/删除/外发）不能被主动预算静默。"""
        decision = _service("opportunities", remaining=0).decide(
            "a", ProactiveCandidate(kind="approval", requires_action=True)
        )
        assert decision.action == ACTION_CONFIRM

    def test_budget_exhausted_is_silent_for_opportunities(self):
        decision = _service("autonomous", remaining=0).decide(
            "a", ProactiveCandidate(kind="insight", confidence=0.9, risk="safe")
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

    def test_autonomous_safe_action_confirms_at_daytime(self):
        from datetime import datetime

        decision = _service("autonomous").decide(
            "a",
            ProactiveCandidate(kind="insight", confidence=0.9, risk="safe"),
            local_now=datetime(2026, 10, 21, 12, 0),
        )
        assert decision.action == ACTION_CONFIRM

    def test_quiet_hours_boundaries(self):
        from datetime import datetime

        assert ProactiveDecisionService._in_quiet_hours(datetime(2026, 10, 21, 22, 0), 22, 8)
        assert ProactiveDecisionService._in_quiet_hours(datetime(2026, 10, 21, 7, 59), 22, 8)
        assert not ProactiveDecisionService._in_quiet_hours(datetime(2026, 10, 21, 8, 0), 22, 8)
        assert not ProactiveDecisionService._in_quiet_hours(datetime(2026, 10, 21, 12, 0), 22, 8)


class TestBudgetWindow:
    def test_local_day_start_uses_user_timezone(self):
        """预算按用户时区自然日重置，而不是服务器 UTC 日。"""
        from datetime import UTC, datetime

        service = ProactiveDecisionService.__new__(ProactiveDecisionService)
        service.db = MagicMock()
        service.get_timezone = MagicMock(return_value="Asia/Shanghai")

        start = service._local_day_start_utc(
            "a", now=datetime(2026, 11, 3, 15, 0, tzinfo=UTC)
        )

        assert start == datetime(2026, 11, 2, 16, 0)

    def test_remaining_budget_query_excludes_shadow_and_results(self):
        """影子/结果/待决策项不占预算：查询必须带状态与 payload 过滤。"""
        from datetime import UTC, datetime

        service = ProactiveDecisionService.__new__(ProactiveDecisionService)
        service.db = MagicMock()
        service.get_timezone = MagicMock(return_value="Asia/Shanghai")
        query = service.db.session.query.return_value
        query.filter.return_value.scalar.return_value = 0

        service._remaining_budget(
            "a", now=datetime(2026, 11, 3, 15, 0, tzinfo=UTC), daily_limit=5
        )

        criteria = query.filter.call_args.args
        assert len(criteria) >= 6
        assert any("status" in str(item) for item in criteria)
        assert any("payload" in str(item) for item in criteria)
