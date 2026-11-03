"""P1 内部事件源：统一入口、预筛、唤醒预算与新事件。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service.proactive_event_service import (
    DEFAULT_DAILY_WAKE_LIMIT,
    ProactiveEvent,
    ProactiveEventService,
)


def _service():
    service = ProactiveEventService.__new__(ProactiveEventService)
    service.db = MagicMock()
    service.redis_client = MagicMock()
    return service


def _event(**overrides):
    base = dict(
        kind="quota_low",
        account_id="a",
        title="t",
        summary="s",
        reason="r",
        source_type="quota",
        source_id="1",
    )
    base.update(overrides)
    return ProactiveEvent(**base)


class TestQuotaLow:
    def test_low_balance_triggers_event(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = (
            SimpleNamespace(available_tokens=50)
        )
        service.ingest = MagicMock(return_value={"id": "x", "action": "confirm"})

        result = service.check_quota_low("a", threshold=100)

        assert result["action"] == "confirm"
        event = service.ingest.call_args.args[0]
        assert event.kind == "quota_low"
        assert event.source_id.startswith("quota-low:")
        assert event.payload["available"] == 50

    def test_sufficient_balance_is_silent(self):
        service = _service()
        service.db.session.query.return_value.filter.return_value.first.return_value = (
            SimpleNamespace(available_tokens=1000)
        )
        service.ingest = MagicMock()

        assert service.check_quota_low("a", threshold=100) is None
        service.ingest.assert_not_called()


class TestPrefilter:
    def test_empty_summary_silences(self):
        service = _service()
        service._emit = MagicMock(return_value={"id": "x", "action": "silent"})

        result = service.ingest(_event(summary="  "))

        assert result["action"] == "silent"
        assert service._emit.call_args.kwargs["action"] == "silent"
        service.redis_client.incr.assert_not_called()

    def test_low_confidence_silences(self):
        service = _service()
        service._emit = MagicMock(return_value={"id": "x", "action": "silent"})

        result = service.ingest(_event(confidence=0.1))

        assert result["action"] == "silent"

    def test_wake_budget_exhausted_silences(self):
        service = _service()
        service.redis_client.incr.return_value = DEFAULT_DAILY_WAKE_LIMIT + 1
        service._emit = MagicMock(return_value={"id": "x", "action": "silent"})

        result = service.ingest(_event())

        assert result["action"] == "silent"
        assert "预算" in service._emit.call_args.kwargs["reason"]

    def test_result_bypasses_low_confidence(self, monkeypatch):
        """结果不是「机会」，不因置信度预筛被静默。"""
        import internal.service.proactive_event_service as mod

        service = _service()
        decision = MagicMock()
        decision.decide.return_value = SimpleNamespace(action="feed", reason="结果")
        monkeypatch.setattr(mod, "ProactiveDecisionService", lambda **kwargs: decision)
        service._emit = MagicMock(return_value={"id": "x", "action": "feed"})

        result = service.ingest(_event(is_result=True, confidence=0.1))

        assert result["action"] == "feed"

    def test_result_does_not_consume_wake_budget(self, monkeypatch):
        """用户交代的结果不应被主动唤醒预算静默。"""
        import internal.service.proactive_event_service as mod

        service = _service()
        service.redis_client.incr.return_value = DEFAULT_DAILY_WAKE_LIMIT + 1
        decision = MagicMock()
        decision.decide.return_value = SimpleNamespace(action="feed", reason="结果")
        monkeypatch.setattr(mod, "ProactiveDecisionService", lambda **kwargs: decision)
        service._emit = MagicMock(return_value={"id": "x", "action": "feed"})

        result = service.ingest(_event(is_result=True))

        assert result["action"] == "feed"
        service.redis_client.incr.assert_not_called()

    def test_required_action_does_not_consume_wake_budget(self, monkeypatch):
        """需用户决策的动作涉及资金/删除/外发，不能被主动预算静默。"""
        import internal.service.proactive_event_service as mod

        service = _service()
        service.redis_client.incr.return_value = DEFAULT_DAILY_WAKE_LIMIT + 1
        decision = MagicMock()
        decision.decide.return_value = SimpleNamespace(action="confirm", reason="确认")
        monkeypatch.setattr(mod, "ProactiveDecisionService", lambda **kwargs: decision)
        service._emit = MagicMock(return_value={"id": "x", "action": "confirm"})

        result = service.ingest(_event(requires_action=True))

        assert result["action"] == "confirm"
        service.redis_client.incr.assert_not_called()

    def test_ambiguous_event_enqueues_assessment(self, monkeypatch):
        import internal.service.proactive_event_service as mod

        service = _service()
        decision = SimpleNamespace(
            needs_assessment=True,
            provisional_action="silent",
            reason="转模型研判",
        )
        monkeypatch.setattr(
            mod,
            "ProactiveDecisionService",
            lambda **kwargs: SimpleNamespace(decide=lambda *a, **k: decision),
        )
        service._emit_assessment = MagicMock(return_value={"id": "x", "action": "assessing"})

        result = service.ingest(_event(confidence=0.4))

        assert result["action"] == "assessing"
        service._emit_assessment.assert_called_once()

    def test_wake_budget_allows_within_limit(self, monkeypatch):
        import internal.service.proactive_event_service as mod

        service = _service()
        service.redis_client.incr.return_value = 1
        decision = MagicMock()
        decision.decide.return_value = SimpleNamespace(action="feed", reason="结果")
        monkeypatch.setattr(mod, "ProactiveDecisionService", lambda **kwargs: decision)
        service._emit = MagicMock(return_value={"id": "x", "action": "feed"})

        result = service.ingest(_event(is_result=True))

        assert result["action"] == "feed"


class TestNewSources:
    def test_membership_expiring_triggers(self):
        from datetime import UTC, datetime, timedelta

        service = _service()
        service.db.session.query.return_value.filter.return_value.order_by.return_value.first.return_value = SimpleNamespace(
            id="m1",
            expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=3),
        )
        service.ingest = MagicMock(return_value={"id": "x", "action": "confirm"})

        result = service.check_membership_expiring("a", days=7)

        assert result["action"] == "confirm"
        event = service.ingest.call_args.args[0]
        assert event.kind == "membership_expiring"
        assert event.source_id.startswith("membership-expiring:")

    def test_storage_quota_triggers_above_threshold(self, monkeypatch):
        import internal.service.storage_quota_service as mod

        fake = MagicMock()
        fake.get_usage_summary.return_value = {
            "usage_percent": 95.2,
            "used_bytes": 95 * 1024**3,
            "total_bytes": 100 * 1024**3,
        }
        monkeypatch.setattr(mod, "StorageQuotaService", lambda **kwargs: fake)
        service = _service()
        service.ingest = MagicMock(return_value={"id": "x", "action": "confirm"})

        result = service.check_storage_quota("a", threshold=90)

        assert result["action"] == "confirm"
        event = service.ingest.call_args.args[0]
        assert event.kind == "storage_quota"
        assert event.payload["usage_percent"] == 95.2

    def test_storage_quota_silent_below_threshold(self, monkeypatch):
        import internal.service.storage_quota_service as mod

        fake = MagicMock()
        fake.get_usage_summary.return_value = {"usage_percent": 10.0}
        monkeypatch.setattr(mod, "StorageQuotaService", lambda **kwargs: fake)
        service = _service()
        service.ingest = MagicMock()

        assert service.check_storage_quota("a", threshold=90) is None
        service.ingest.assert_not_called()

    def test_storage_quota_soft_level_includes_recycle_bytes(self, monkeypatch):
        import internal.service.storage_quota_service as mod

        fake = MagicMock()
        fake.get_usage_summary.return_value = {
            "usage_percent": 85.0,
            "used_bytes": 85 * 1024**3,
            "total_bytes": 100 * 1024**3,
            "cloud": {"recycle_bytes": 3 * 1024**3},
        }
        monkeypatch.setattr(mod, "StorageQuotaService", lambda **kwargs: fake)
        service = _service()
        service.ingest = MagicMock(return_value={"id": "x", "action": "confirm"})

        service.check_storage_quota("a")

        event = service.ingest.call_args.args[0]
        assert event.payload["level"] == "soft"
        assert event.source_id.startswith("storage-quota-soft:")
        assert event.payload["recycle_bytes"] == 3 * 1024**3
        assert "回收站" in event.summary

    def test_storage_quota_high_level_is_priority(self, monkeypatch):
        import internal.service.storage_quota_service as mod

        fake = MagicMock()
        fake.get_usage_summary.return_value = {
            "usage_percent": 95.0,
            "used_bytes": 95 * 1024**3,
            "total_bytes": 100 * 1024**3,
            "cloud": {"recycle_bytes": 0},
        }
        monkeypatch.setattr(mod, "StorageQuotaService", lambda **kwargs: fake)
        service = _service()
        service.ingest = MagicMock(return_value={"id": "x", "action": "confirm"})

        service.check_storage_quota("a")

        event = service.ingest.call_args.args[0]
        assert event.payload["level"] == "high"
        assert event.priority == "high"
        assert event.source_id.startswith("storage-quota-high:")


def test_source_registry_lists_all_sources():
    from internal.exception import FailException

    service = ProactiveEventService(db=MagicMock(), redis_client=MagicMock())
    assert set(service.source_kinds()) == {
        "quota",
        "device_offline",
        "goal_stalled",
        "membership_expiry",
        "storage_quota",
        "recycle_purged",
        "document_index_failed",
    }
    try:
        service.run_source("unknown")
    except FailException:
        pass
    else:
        raise AssertionError("未知 source 应抛 FailException")


def test_report_recycle_auto_purged_builds_event():
    service = _service()
    captured = []
    service.ingest = lambda event: captured.append(event)

    service.report_recycle_auto_purged(
        "a",
        purged_count=3,
        freed_bytes=2 * 1024**3,
        cap_bytes=20 * 1024**3,
    )

    event = captured[0]
    assert event.kind == "storage_recycle_auto_purge"
    assert event.payload["purged_count"] == 3
    assert event.payload["cap_bytes"] == 20 * 1024**3
    assert event.source_id.startswith("recycle-auto-purge:")


def test_report_document_index_failed_builds_explainable_event():
    service = _service()
    captured = []
    service.ingest = lambda event: captured.append(event)

    service.report_document_index_failed(
        account_id="a",
        document_id="doc-1",
        document_name="合同.pdf",
        knowledge_base_id="kb-1",
        error="unsupported format\nsecond line",
    )

    event = captured[0]
    assert event.kind == "document_failed"
    assert "合同.pdf" in event.summary
    assert "\n" not in event.summary
    assert event.reason
    assert event.source_id == "document-index-failed:doc-1"
    assert event.payload["document_id"] == "doc-1"
    assert event.payload["knowledge_base_id"] == "kb-1"
    assert "unsupported format" in event.payload["error"]


def test_report_document_index_failed_requires_owner():
    service = _service()
    captured = []
    service.ingest = lambda event: captured.append(event)

    assert service.report_document_index_failed("", "doc-1") is None
    assert service.report_document_index_failed("a", "") is None
    assert captured == []
