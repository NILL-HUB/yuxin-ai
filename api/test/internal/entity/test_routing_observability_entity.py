from internal.entity.routing_observability_entity import RoutingLogMetricsSummary


def test_metrics_summary_should_default_to_zero_values():
    summary = RoutingLogMetricsSummary()

    assert summary.to_dict() == {
        "total_count": 0,
        "success_count": 0,
        "failure_count": 0,
        "fallback_count": 0,
        "total_credits": 0,
        "avg_latency_ms": 0,
        "agent_pool_hit_rate": 0,
        "tool_pool_hit_rate": 0,
        "agent_hit_rate": 0,
        "tool_success_rate": 0,
    }
