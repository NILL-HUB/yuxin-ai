"""任务质量看板聚合口径。"""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from internal.model import TaskEpisode
from internal.service.quality_insight_service import QualityInsightService, _rate


class _StubQuery:
    def __init__(self, *, one_value=None, rows=None, count_value=0):
        self._one = one_value
        self._rows = rows or []
        self._count = count_value

    def filter(self, *_args, **_kwargs):
        return self

    def with_entities(self, *_args, **_kwargs):
        return self

    def group_by(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def offset(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def one(self):
        return self._one

    def all(self):
        return self._rows

    def count(self):
        return self._count


class _StubSession:
    def __init__(self, queries):
        self._queries = list(queries)

    def query(self, *_args, **_kwargs):
        return self._queries.pop(0)


@contextmanager
def _auto_commit():
    yield


def _service(queries):
    db = SimpleNamespace(session=_StubSession(queries), auto_commit=lambda: _auto_commit())
    return QualityInsightService(db)


def test_rate_handles_zero_denominator():
    assert _rate(0, 0) == 0.0
    assert _rate(1, 4) == 0.25


def test_overview_computes_rates_and_tool_failure():
    agg = SimpleNamespace(
        total=100,
        pending=50,
        resolved=30,
        unresolved=10,
        failed=8,
        abandoned=2,
        tool_calls=200,
        tool_failures=10,
        avg_latency_ms=3200.5,
        avg_tool_calls=2.0,
    )
    feedback = SimpleNamespace(total=20, positive=15, negative=5)
    service = _service([_StubQuery(one_value=agg), _StubQuery(one_value=feedback)])

    result = service.overview()

    assert result["total"] == 100
    assert result["by_outcome"]["pending"] == 50
    assert result["resolution_rate"] == 0.3
    assert result["failure_rate"] == 0.08
    assert result["tool_failure_rate"] == 0.05
    assert result["negative_rate"] == 0.25
    assert result["avg_latency_ms"] == 3200.5


def test_overview_handles_empty_dataset():
    agg = SimpleNamespace(
        total=0,
        pending=0,
        resolved=0,
        unresolved=0,
        failed=0,
        abandoned=0,
        tool_calls=0,
        tool_failures=0,
        avg_latency_ms=0,
        avg_tool_calls=0,
    )
    feedback = SimpleNamespace(total=0, positive=0, negative=0)
    service = _service([_StubQuery(one_value=agg), _StubQuery(one_value=feedback)])

    result = service.overview()

    assert result["total"] == 0
    assert result["resolution_rate"] == 0.0
    assert result["negative_rate"] == 0.0


def test_agent_health_compares_baseline_window():
    current = SimpleNamespace(
        total=30, resolved=21, unresolved=6, failed=3, tool_calls=60, tool_failures=3
    )
    baseline = SimpleNamespace(
        total=30, resolved=27, unresolved=2, failed=1, tool_calls=50, tool_failures=2
    )
    service = _service([_StubQuery(one_value=current), _StubQuery(one_value=baseline)])

    health = service.agent_health(app_id="a1", days=14)

    assert health["low_sample"] is False
    assert health["baseline"]["resolution_rate"] == 0.9
    assert health["resolution_rate"] == 0.7
    # 解决率跌 20pp，超过 5pp 阈值
    assert health["degraded"] is True


def test_agent_health_skips_gate_on_low_sample():
    small = SimpleNamespace(
        total=5, resolved=5, unresolved=0, failed=0, tool_calls=5, tool_failures=0
    )
    service = _service([_StubQuery(one_value=small), _StubQuery(one_value=small)])

    health = service.agent_health(app_id="a1")

    assert health["low_sample"] is True
    assert health["degraded"] is False


def test_distribution_rejects_unknown_dimension():
    service = _service([])

    with pytest.raises(ValueError):
        service.distribution(dimension="account_id")


def test_distribution_maps_empty_key_to_unknown():
    service = _service([_StubQuery(rows=[SimpleNamespace(key="", value=3)])])

    result = service.distribution(dimension="attribution")

    assert result == [{"key": "unknown", "value": 3}]


def test_page_returns_paginator_and_truncates_signature():
    episode = TaskEpisode()
    episode.id = "e1"
    episode.message_id = "m1"
    episode.account_id = "a1"
    episode.conversation_id = "c1"
    episode.app_id = None
    episode.task_category = "data_export"
    episode.task_signature = "x" * 200
    episode.outcome = "failed"
    episode.end_reason = "error"
    episode.attribution = "tool_failure"
    episode.tool_calls = 3
    episode.tool_failures = 2
    episode.tool_blocked = 0
    episode.subtask_total = 0
    episode.subtask_failed = 0
    episode.latency_ms = 1200
    episode.total_token_count = 100
    episode.total_price = 0.01
    episode.user_reaction = {"correction": True}
    episode.created_at = None

    service = _service([_StubQuery(rows=[episode], count_value=1)])

    result = service.page(current_page=1, page_size=20)

    assert result["paginator"] == {
        "total_record": 1,
        "current_page": 1,
        "page_size": 20,
        "total_page": 1,
    }
    assert len(result["list"][0]["task_signature"]) == 120
    assert result["list"][0]["attribution"] == "tool_failure"


def test_feedback_page_shapes_rows():
    from internal.model import MessageFeedback

    item = MessageFeedback()
    item.id = "f1"
    item.account_id = "a1"
    item.conversation_id = "c1"
    item.message_id = "m1"
    item.rating = "negative"
    item.reason = "incorrect"
    item.comment = "c" * 600
    item.created_at = None

    service = _service([_StubQuery(rows=[item], count_value=1)])

    result = service.feedback_page(rating="negative")

    assert result["paginator"]["total_record"] == 1
    assert result["list"][0]["rating"] == "negative"
    assert len(result["list"][0]["comment"]) == 500
