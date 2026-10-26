from types import SimpleNamespace
from uuid import uuid4

from internal.service.routing_quality_metrics_service import (
    RoutingQualityMetricsService,
)


def _routing_log(**kwargs):
    defaults = {
        "id": uuid4(),
        "routing_decision": {
            "intent": "general_qa",
            "recommended_model_tier": "cheap",
            "agent_subset": {"matched_agent_pools": ["general"]},
            "tool_subset": {"matched_tool_pools": ["search"]},
        },
        "cost_summary": {"estimated_credits": 2},
        "latency_ms": 100,
        "fallback_reason": "",
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _feedback(routing_log_id, rating=4):
    return SimpleNamespace(routing_log_id=routing_log_id, rating=rating)


def test_quality_metrics_should_return_empty_structure():
    metrics = RoutingQualityMetricsService().build_metrics(
        routing_logs=[],
        feedback_items=[],
    )

    assert metrics == {
        "total_count": 0,
        "feedback_count": 0,
        "avg_rating": 0,
        "fallback_rate": 0,
        "avg_latency_ms": 0,
        "avg_cost_credits": 0,
        "quality_by_task_type": {},
        "quality_by_agent_pool": {},
        "quality_by_tool_pool": {},
        "quality_by_model": {},
        # 脱敏真实状态：策略开关 + 实际已脱敏日志条数
        "redaction_enabled": False,
        "redacted_log_count": 0,
    }


def test_quality_metrics_should_calculate_aggregate_values():
    log_a = _routing_log()
    log_b = _routing_log(
        routing_decision={
            "intent": "multi_agent_task",
            "recommended_model_tier": "premium",
            "agent_subset": {"matched_agent_pools": ["research"]},
            "tool_subset": {"matched_tool_pools": ["browser"]},
        },
        cost_summary={"estimated_credits": 6},
        latency_ms=300,
        fallback_reason="timeout",
    )

    metrics = RoutingQualityMetricsService().build_metrics(
        routing_logs=[log_a, log_b],
        feedback_items=[_feedback(log_a.id, 5), _feedback(log_b.id, 3)],
    )

    assert metrics["total_count"] == 2
    assert metrics["feedback_count"] == 2
    assert metrics["avg_rating"] == 4
    assert metrics["fallback_rate"] == 0.5
    assert metrics["avg_latency_ms"] == 200
    assert metrics["avg_cost_credits"] == 4
    assert metrics["quality_by_task_type"]["general_qa"]["avg_rating"] == 5
    assert metrics["quality_by_agent_pool"]["research"]["avg_rating"] == 3
    assert metrics["quality_by_tool_pool"]["browser"]["count"] == 1
    assert metrics["quality_by_model"]["premium"]["avg_rating"] == 3


def test_quality_metrics_should_derive_pool_hits_when_decision_subset_missing():
    log = _routing_log(
        routing_decision={
            "intent": "qa",
            "recommended_model_tier": "cheap",
            "agent_subset": {},
            "tool_subset": {},
        },
        agent_pool_hits=[
            {"metadata": {"primary_pool": "research"}},
            {"pool": "general"},
        ],
        tool_pool_hits=[
            {"metadata": {"tool_pool": "builtin"}},
            {"source_type": "knowledge"},
        ],
    )

    metrics = RoutingQualityMetricsService().build_metrics(
        routing_logs=[log],
        feedback_items=[],
    )

    assert metrics["quality_by_agent_pool"]["research"]["count"] == 1
    assert metrics["quality_by_agent_pool"]["general"]["count"] == 1
    assert metrics["quality_by_tool_pool"]["builtin"]["count"] == 1
    assert metrics["quality_by_tool_pool"]["knowledge"]["count"] == 1


def test_task_type_normalizes_sentence_intent_to_execution_mode():
    """完整用户句子不得成为 task_type key：回落到系统执行模式（脱敏）。"""
    sentence = "查询用户本人的手机号并写进长期记忆"
    log = _routing_log(
        routing_decision={
            "intent": sentence,
            "execution_mode": "single_agent",
            "recommended_model_tier": "1",
        },
    )

    metrics = RoutingQualityMetricsService().build_metrics(
        routing_logs=[log],
        feedback_items=[],
    )

    assert list(metrics["quality_by_task_type"]) == ["single_agent"]
    assert sentence not in metrics["quality_by_task_type"]


def test_task_type_falls_back_to_unknown_without_canonical_or_mode():
    log = _routing_log(
        routing_decision={"intent": "一段没有执行模式的用户原话", "recommended_model_tier": "1"},
    )

    metrics = RoutingQualityMetricsService().build_metrics(
        routing_logs=[log],
        feedback_items=[],
    )

    assert list(metrics["quality_by_task_type"]) == ["unknown"]


def test_agent_pool_uses_real_agent_pool_field_from_hits_and_selected_agents():
    """真实数据把池名写在 agent_pool_hits[*].agent_pool / selected_agents[*].agent_pool。"""
    from_selected = _routing_log(
        routing_decision={
            "intent": "single_agent",
            "recommended_model_tier": "1",
            "agent_subset": {
                "selected_agents": [{"task_id": "t1", "agent_pool": "general"}],
            },
        },
    )
    from_hits = _routing_log(
        routing_decision={"intent": "single_agent", "recommended_model_tier": "1", "agent_subset": {}},
        agent_pool_hits=[{"agent_pool": "code"}, {"agent_pool": "knowledge"}],
    )

    metrics = RoutingQualityMetricsService().build_metrics(
        routing_logs=[from_selected, from_hits],
        feedback_items=[],
    )

    pools = metrics["quality_by_agent_pool"]
    assert pools["general"]["count"] == 1
    assert pools["code"]["count"] == 1
    assert pools["knowledge"]["count"] == 1
    assert "unknown" not in pools


def test_redaction_flags_reflect_log_column_and_policy(monkeypatch):
    log = _routing_log(redaction_enabled=True)
    plain = _routing_log(redaction_enabled=False)
    from internal.service import routing_quality_metrics_service as module

    monkeypatch.setattr(module.RoutingQualityMetricsService, "_redaction_policy_enabled", staticmethod(lambda: True))

    metrics = RoutingQualityMetricsService().build_metrics(
        routing_logs=[log, plain],
        feedback_items=[],
    )

    assert metrics["redaction_enabled"] is True
    assert metrics["redacted_log_count"] == 1
