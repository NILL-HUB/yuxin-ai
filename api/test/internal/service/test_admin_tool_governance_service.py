from types import SimpleNamespace

import pytest

from internal.service.admin_tool_governance_service import AdminToolGovernanceService


class _QueryStub:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def all(self):
        return self.rows


class _SessionStub:
    def __init__(self, pool_rows=None):
        self.pool_rows = pool_rows or []
        self.added = []

    def query(self, *_args, **_kwargs):
        return _QueryStub(self.pool_rows)

    def add(self, row):
        self.added.append(row)

    def commit(self):
        pass


def _service(pool_rows=None):
    return AdminToolGovernanceService(session=_SessionStub(pool_rows))


def test_create_policy_requires_confirmation_by_default():
    service = _service()

    result = service.create_policy({"tool_id": "weather_api"})

    assert result["require_confirmation"] is True
    assert service.session.added[0].require_confirmation is True


def test_create_policy_allows_explicit_confirmation_opt_out():
    service = _service()

    result = service.create_policy(
        {"tool_id": "weather_api", "require_confirmation": False}
    )

    assert result["require_confirmation"] is False


def test_create_policy_rejects_unknown_or_disabled_agent_pools():
    service = _service([SimpleNamespace(name="general")])

    with pytest.raises(ValueError, match="legacy"):
        service.create_policy(
            {"tool_id": "weather_api", "allowed_pools": ["general", "legacy"]}
        )

    assert service.session.added == []


def test_create_policy_normalizes_enabled_agent_pools():
    service = _service([SimpleNamespace(name="general"), SimpleNamespace(name="coding")])

    result = service.create_policy(
        {
            "tool_id": "weather_api",
            "allowed_pools": ["coding", "general", "coding", " "],
        }
    )

    assert result["allowed_pools"] == ["coding", "general"]


def test_create_policy_persists_execution_contract():
    service = _service()

    result = service.create_policy(
        {
            "tool_id": "web_extract",
            "execution_mode": "worker",
            "timeout_kind": "timed",
            "timeout_ms": 25_000,
            "cancellation_supported": True,
            "max_concurrency": 4,
        }
    )

    row = service.session.added[0]
    assert (row.execution_mode, row.timeout_kind, row.timeout_ms) == ("worker", "timed", 25000)
    assert row.cancellation_supported is True
    assert row.max_concurrency == 4
    assert result["timeout_ms"] == 25000


def test_create_policy_rejects_invalid_contract_values():
    service = _service()

    with pytest.raises(ValueError, match="execution_mode"):
        service.create_policy({"tool_id": "t1", "execution_mode": "magic"})
    with pytest.raises(ValueError, match="timeout_ms"):
        service.create_policy({"tool_id": "t2", "timeout_ms": 1})
    with pytest.raises(ValueError, match="max_concurrency"):
        service.create_policy({"tool_id": "t3", "max_concurrency": 999})


def test_no_timeout_contract_clears_timeout_ms():
    service = _service()

    result = service.create_policy(
        {"tool_id": "render_video", "timeout_kind": "none", "timeout_ms": 30_000}
    )

    assert result["timeout_kind"] == "none"
    assert result["timeout_ms"] is None
