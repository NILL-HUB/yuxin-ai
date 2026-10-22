"""P1 内部事件源：配额提醒、设备离线提醒。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service.proactive_decision_service import ProactiveCandidate
from internal.service.proactive_event_service import ProactiveEventService


def _service():
    service = ProactiveEventService.__new__(ProactiveEventService)
    service.db = MagicMock()
    return service


class TestQuotaLow:
    def test_low_balance_triggers_event(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = (
            SimpleNamespace(available_tokens=50)
        )
        service._publish = MagicMock(return_value={"id": "x", "decision": "confirm"})

        result = service.check_quota_low("a", threshold=100)

        assert result["decision"] == "confirm"
        kwargs = service._publish.call_args.kwargs
        assert kwargs["source_id"].startswith("quota-low:")
        assert kwargs["payload"]["available"] == 50

    def test_sufficient_balance_is_silent(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = (
            SimpleNamespace(available_tokens=1000)
        )
        service._publish = MagicMock()

        assert service.check_quota_low("a", threshold=100) is None
        service._publish.assert_not_called()

    def test_missing_account_is_silent(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = None
        service._publish = MagicMock()

        assert service.check_quota_low("a") is None


class TestPublishStatus:
    def test_silent_decision_writes_shadow(self, monkeypatch):
        import internal.service.proactive_event_service as mod

        decision = MagicMock()
        decision.decide.return_value = SimpleNamespace(action="silent")
        feed = MagicMock()
        feed.publish.return_value = SimpleNamespace(id="x")
        monkeypatch.setattr(mod, "ProactiveDecisionService", lambda **kwargs: decision)
        monkeypatch.setattr(mod, "ProactiveFeedService", lambda **kwargs: feed)
        service = _service()

        result = service._publish(
            "a",
            ProactiveCandidate(kind="quota_low"),
            title="t",
            summary="s",
            reason="r",
            source_type="quota",
            source_id="1",
        )

        assert result["decision"] == "silent"
        assert feed.publish.call_args.kwargs["status"] == "shadow"

    def test_non_silent_decision_writes_unread(self, monkeypatch):
        import internal.service.proactive_event_service as mod

        decision = MagicMock()
        decision.decide.return_value = SimpleNamespace(action="confirm")
        feed = MagicMock()
        feed.publish.return_value = SimpleNamespace(id="x")
        monkeypatch.setattr(mod, "ProactiveDecisionService", lambda **kwargs: decision)
        monkeypatch.setattr(mod, "ProactiveFeedService", lambda **kwargs: feed)
        service = _service()

        service._publish(
            "a",
            ProactiveCandidate(kind="quota_low"),
            title="t",
            summary="s",
            reason="r",
            source_type="quota",
            source_id="1",
        )

        assert feed.publish.call_args.kwargs["status"] == "unread"
