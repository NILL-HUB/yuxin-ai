from uuid import uuid4

import pytest

from internal.service.global_control_config_service import GlobalControlConfigService
from internal.service.routing_log_retention_service import (
    DEFAULT_ROUTING_LOG_RETENTION_DAYS,
    RoutingLogRetentionService,
)


class TestRoutingLogRetentionService:
    @pytest.fixture
    def service(self):
        return RoutingLogRetentionService(db=None)

    def test_get_retention_days_returns_default_when_config_missing(self, service, monkeypatch):
        monkeypatch.setattr(
            GlobalControlConfigService,
            "get_routing_log",
            classmethod(lambda cls: {"retention_days": None, "redaction_enabled": False}),
        )
        assert service.get_retention_days() == DEFAULT_ROUTING_LOG_RETENTION_DAYS

    def test_get_retention_days_reads_value_from_config(self, service, monkeypatch):
        monkeypatch.setattr(
            GlobalControlConfigService,
            "get_routing_log",
            classmethod(lambda cls: {"retention_days": 45, "redaction_enabled": True}),
        )
        assert service.get_retention_days() == 45

    def test_get_retention_days_falls_back_on_invalid_value(self, service, monkeypatch):
        monkeypatch.setattr(
            GlobalControlConfigService,
            "get_routing_log",
            classmethod(lambda cls: {"retention_days": "not-a-number", "redaction_enabled": False}),
        )
        assert service.get_retention_days() == DEFAULT_ROUTING_LOG_RETENTION_DAYS

    def test_set_settings_updates_global_config(self, service, monkeypatch):
        calls = []

        def _update(self, section, patch):
            calls.append((section, patch))
            return patch

        monkeypatch.setattr(GlobalControlConfigService, "update_config", _update)
        monkeypatch.setattr(
            GlobalControlConfigService,
            "get_routing_log",
            classmethod(lambda cls: {"retention_days": 60, "redaction_enabled": True}),
        )

        result = service.set_settings(
            retention_days=60,
            redaction_enabled=True,
            admin_user_id=uuid4(),
        )

        assert result["retention_days"] == 60
        assert result["redaction_enabled"] is True
        assert calls == [("routing_log", {"retention_days": 60, "redaction_enabled": True})]

    def test_set_retention_days_rejects_zero(self, service):
        with pytest.raises(ValueError):
            service.set_retention_days(0, uuid4())

    def test_set_retention_days_rejects_out_of_range(self, service):
        with pytest.raises(ValueError):
            service.set_retention_days(5000, uuid4())

    def test_set_retention_days_rejects_non_integer(self, service):
        with pytest.raises(ValueError):
            service.set_retention_days("abc", uuid4())

    def test_describe_returns_metadata(self, service, monkeypatch):
        monkeypatch.setattr(
            GlobalControlConfigService,
            "get_routing_log",
            classmethod(lambda cls: {"retention_days": 30, "redaction_enabled": False}),
        )

        desc = service.describe()

        assert desc["retention_days"] == DEFAULT_ROUTING_LOG_RETENTION_DAYS
        assert desc["redaction_enabled"] is False
        assert desc["default_retention_days"] == DEFAULT_ROUTING_LOG_RETENTION_DAYS
        assert desc["code"] == "routing_log"
