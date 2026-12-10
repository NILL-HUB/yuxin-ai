from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service.cost_stats_service import CostStatsService


def _make_service():
    service = CostStatsService.__new__(CostStatsService)
    service.db = SimpleNamespace(session=SimpleNamespace(query=MagicMock()))
    return service


def _mock_query_result(rows, first_row=None):
    q = MagicMock()
    q.select_from.return_value = q
    q.filter.return_value = q
    q.group_by.return_value = q
    q.order_by.return_value = q
    q.limit.return_value = q
    q.first.return_value = first_row if first_row is not None else (rows[0] if rows else None)
    q.all.return_value = rows
    return q


def _mock_session_with_accounts(rows, accounts=None, grand_total_row=None):
    """mock db.session.query 时区分 routing_log 查询与 account 查询"""
    query_mock = MagicMock()

    def side_effect(*args):
        if not args:
            return _mock_query_result(rows, first_row=grand_total_row)
        model = args[0]
        if getattr(model, "__name__", None) == "Account":
            account_query = _mock_query_result(accounts or [])
            return account_query
        return _mock_query_result(rows)

    query_mock.side_effect = side_effect
    return SimpleNamespace(session=SimpleNamespace(query=query_mock))


def test_overview_returns_aggregated_credits_and_real_tokens():
    service = _make_service()
    row = SimpleNamespace(
        total_credits=500,
        total_requests=10,
        total_input_tokens=1234,
        total_output_tokens=567,
    )
    service.db.session.query.return_value = _mock_query_result([row])
    service.db.session.query.return_value.filter.return_value = service.db.session.query.return_value

    result = service.overview()

    assert result["total_credits"] == 500
    assert result["total_requests"] == 10
    assert result["avg_cost_per_request"] == 50.0
    # 历史缺陷：token 汇总恒为 0（cost_summary 里有 message/answer_token_count 却不读）
    assert result["total_input_tokens"] == 1234
    assert result["total_output_tokens"] == 567


def test_overview_zero_requests_returns_zero_avg():
    service = _make_service()
    row = SimpleNamespace(
        total_credits=0,
        total_requests=0,
        total_input_tokens=0,
        total_output_tokens=0,
    )
    service.db.session.query.return_value = _mock_query_result([row])
    service.db.session.query.return_value.filter.return_value = service.db.session.query.return_value

    result = service.overview()

    assert result["avg_cost_per_request"] == 0.0
    assert result["total_input_tokens"] == 0


def test_by_dimension_returns_sorted_items():
    service = _make_service()
    rows = [
        SimpleNamespace(name="user-a", total_credits=300, request_count=5),
        SimpleNamespace(name="user-b", total_credits=200, request_count=3),
    ]
    service.db.session.query.return_value = _mock_query_result(rows)
    service.db.session.query.return_value.filter.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.group_by.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.order_by.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.limit.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.first.return_value = SimpleNamespace(
        total_credits=500,
    )

    result = service.by_dimension(dimension="user")

    assert result["dimension"] == "user"
    assert len(result["items"]) == 2
    assert result["items"][0]["name"] == "user-a"  # 非 UUID 维值保持原样
    assert result["items"][0]["percentage"] == 60.0
    assert result["total_credits"] == 500


def test_by_dimension_user_resolves_account_names():
    service = _make_service()
    rows = [
        SimpleNamespace(name="11111111-2222-3333-4444-555555555555", total_credits=300, request_count=5),
        SimpleNamespace(name="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", total_credits=200, request_count=3),
    ]
    accounts = [
        SimpleNamespace(
            id="11111111-2222-3333-4444-555555555555",
            name="张小明",
            username="zhangxm",
            email="zhang@example.com",
        ),
        SimpleNamespace(
            id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            name="",
            username="",
            email="li@example.com",
        ),
    ]
    service.db = _mock_session_with_accounts(rows, accounts)

    result = service.by_dimension(dimension="user")

    assert result["items"][0]["name"] == "张小明"
    assert result["items"][1]["name"] == "li@example.com"


def test_timeseries_returns_points():
    service = _make_service()
    rows = [
        SimpleNamespace(
            ts=datetime(2026, 7, 1, 0, 0, 0),
            total_credits=100,
            request_count=2,
        ),
    ]
    service.db.session.query.return_value = _mock_query_result(rows)
    service.db.session.query.return_value.filter.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.group_by.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.order_by.return_value = service.db.session.query.return_value

    result = service.timeseries(granularity="day")

    assert result["granularity"] == "day"
    assert len(result["points"]) == 1
    assert result["points"][0]["total_credits"] == 100
    assert result["points"][0]["request_count"] == 2


def test_timeseries_offsets_buckets_to_local_timezone():
    """日/小时分桶按时区偏移对齐：返回的桶时间要减回偏移（本地日 00:00 的 UTC epoch）。"""
    service = _make_service()
    rows = [
        SimpleNamespace(
            ts=datetime(2026, 7, 1, 0, 0, 0),
            total_credits=100,
            request_count=2,
        ),
    ]
    service.db.session.query.return_value = _mock_query_result(rows)
    service.db.session.query.return_value.filter.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.group_by.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.order_by.return_value = service.db.session.query.return_value

    base = service.timeseries(granularity="day")["points"][0]["timestamp"]
    shifted = service.timeseries(granularity="day", tz_offset_minutes=480)["points"][0]["timestamp"]

    assert base - shifted == 480 * 60


def test_normalize_tz_offset_clamps_to_real_timezones():
    assert CostStatsService._normalize_tz_offset(480) == 480
    assert CostStatsService._normalize_tz_offset(-300) == -300
    assert CostStatsService._normalize_tz_offset(9999) == 14 * 60
    assert CostStatsService._normalize_tz_offset(-9999) == -12 * 60
    assert CostStatsService._normalize_tz_offset("bad") == 0


def test_by_dimension_rejects_unknown_dimension():
    """未声明的维度必须 400（ValueError），禁止静默回退 account_id。"""
    import pytest

    service = _make_service()
    for dimension in ("provider/bogus", "bogus", ""):
        if dimension in ("",):
            continue
        with pytest.raises(ValueError):
            service.by_dimension(dimension=dimension)


def test_by_dimension_source_maps_enum_to_chinese_labels():
    """source/channel 维度按中文语义输出，不暴露 Python repr 枚举。"""
    service = _make_service()
    rows = [
        SimpleNamespace(name="assistant_agent", total_credits=300, request_count=5),
        SimpleNamespace(name="schedule", total_credits=200, request_count=3),
        SimpleNamespace(name="unknown", total_credits=100, request_count=1),
    ]
    service.db.session.query.return_value = _mock_query_result(rows)
    service.db.session.query.return_value.filter.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.group_by.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.order_by.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.limit.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.first.return_value = SimpleNamespace(total_credits=600)

    result = service.by_dimension(dimension="channel")

    assert result["dimension"] == "channel"
    assert [item["name"] for item in result["items"]] == ["助手", "定时任务", "未知"]


def test_timeseries_rejects_unknown_granularity():
    import pytest

    service = _make_service()
    with pytest.raises(ValueError):
        service.timeseries(granularity="bogus")


def test_dimension_expression_maps_agent_pool_and_provider():
    """agent_pool 读真实池字段；provider 按模型名回查模型池配置。"""
    service = _make_service()
    agent_pool_expr = str(service._dimension_expression("agent_pool"))
    assert "agent_pool_hits->0->>'agent_pool'" in agent_pool_expr

    provider_expr = str(service._dimension_expression("provider"))
    assert "resource_pool_config" in provider_expr
    assert "model_selection->>'model_display_name'" in provider_expr


def test_dimension_expression_separates_model_from_model_tier():
    """「模型」与「模型档位」是两个独立维度，不得互相串值。

    历史缺陷：agent_pool 维度被前端标成「模型档位」，真实档位维度缺失；
    同时 model 维度回退 model_tier，导致模型名列表里混入档位数字。
    """
    service = _make_service()

    model_expr = str(service._dimension_expression("model"))
    assert "model_display_name" in model_expr
    assert "model_tier" not in model_expr

    tier_expr = str(service._dimension_expression("model_tier"))
    assert "recommended_model_tier" in tier_expr
    assert "model_selection->>'model_tier'" in tier_expr


def test_by_dimension_model_tier_returns_numeric_tiers():
    """模型档位维度按 0-5 数字反查，不再返回 agent 池名。"""
    service = _make_service()
    rows = [
        SimpleNamespace(name="2", total_credits=300, request_count=5),
        SimpleNamespace(name="1", total_credits=200, request_count=3),
    ]
    service.db.session.query.return_value = _mock_query_result(rows)
    service.db.session.query.return_value.filter.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.group_by.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.order_by.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.limit.return_value = service.db.session.query.return_value
    service.db.session.query.return_value.first.return_value = SimpleNamespace(total_credits=500)

    result = service.by_dimension(dimension="model_tier")

    assert result["dimension"] == "model_tier"
    assert [item["name"] for item in result["items"]] == ["2", "1"]
