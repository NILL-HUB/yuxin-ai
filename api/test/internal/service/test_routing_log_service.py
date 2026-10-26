from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from internal.model import RoutingLog
from internal.service.routing_log_service import RoutingLogService


class _QueryStub:
    def __init__(self, *, all_result=None, count_result=0):
        self._all_result = [] if all_result is None else all_result
        self._count_result = count_result

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def offset(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def count(self):
        return self._count_result

    def all(self):
        return self._all_result


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])

    def query(self, *_args, **_kwargs):
        if self._queries:
            return self._queries.pop(0)
        return _QueryStub()


@contextmanager
def _auto_commit():
    yield


def _fake_db(session):
    return SimpleNamespace(session=session, auto_commit=lambda: _auto_commit())


def test_record_should_persist_routing_decision_candidates_filters_and_billing(monkeypatch):
    service = RoutingLogService(db=_fake_db(_SessionStub()))
    created = []
    monkeypatch.setattr(service, "create", lambda model, **kwargs: created.append((model, kwargs)) or SimpleNamespace(**kwargs))

    result = service.record(
        account_id=uuid4(),
        message_id=uuid4(),
        routing_decision={"intent": "tool_task"},
        agent_candidates=[{"name": "Agent"}],
        filtered_out_agents=[{"name": "Draft", "reason": "app_not_published"}],
        tool_candidates=[{"name": "search"}],
        filtered_out_tools=[{"name": "delete", "reason": "high_risk_requires_confirmation"}],
        knowledge_hits=[{"name": "系统知识"}],
        billing_events=[{"event": "billing_delta", "total_credits": 3}],
        status="success",
        user_query="帮我分析市场",
        task_classification={"complexity": "complex"},
        model_selection={"model_id": "deepseek-chat"},
        agent_pool_hits=[{"pool": "research"}],
        tool_pool_hits=[{"pool": "web"}],
        key_usage={"key_id": "key-1"},
        cost_summary={"total_credits": 3},
        latency_ms=1200,
        fallback_reason="",
        redaction_enabled=True,
    )

    assert created[0][0] is RoutingLog
    assert result.routing_decision == {"intent": "tool_task"}
    assert result.filtered_out_tools[0]["reason"] == "high_risk_requires_confirmation"
    assert result.user_query == "[REDACTED]"
    assert result.task_classification == {"complexity": "complex"}
    assert result.model_selection == {"model_id": "deepseek-chat"}
    assert result.agent_pool_hits == [{"pool": "research"}]
    assert result.tool_pool_hits == [{"pool": "web"}]
    assert result.key_usage == {"key_id": "key-1"}
    assert result.cost_summary == {"total_credits": 3}
    assert result.latency_ms == 1200
    assert result.redaction_enabled is True


def test_create_pending_should_carry_message_id(monkeypatch):
    service = RoutingLogService(db=_fake_db(_SessionStub()))
    created = []
    monkeypatch.setattr(
        service,
        "create",
        lambda model, **kwargs: created.append((model, kwargs))
        or SimpleNamespace(id=uuid4(), **kwargs),
    )

    message_id = uuid4()
    service.create_pending(
        account_id=uuid4(),
        user_query="帮我查询资料",
        invoke_from="web",
        message_id=message_id,
    )

    assert created[0][0] is RoutingLog
    assert created[0][1]["message_id"] == message_id


def test_page_should_return_serialized_logs_with_filters():
    log = SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        message_id=uuid4(),
        routing_decision={"intent": "general_qa"},
        agent_candidates=[],
        filtered_out_agents=[],
        tool_candidates=[],
        filtered_out_tools=[],
        knowledge_hits=[],
        billing_events=[],
        invoke_from="web",
        user_query="帮我分析市场",
        task_classification={"complexity": "complex"},
        model_selection={"model_id": "deepseek-chat"},
        agent_pool_hits=[{"pool": "research"}],
        tool_pool_hits=[{"pool": "web"}],
        key_usage={"key_id": "key-1"},
        cost_summary={"total_credits": 3},
        latency_ms=1200,
        fallback_reason="quota_exhausted",
        redaction_enabled=True,
        retention_expires_at=None,
        status="success",
        created_at=None,
    )
    service = RoutingLogService(
        db=_fake_db(
            _SessionStub([
                _QueryStub(count_result=1),
                _QueryStub(all_result=[log]),
            ])
        )
    )

    result = service.page(
        page=1,
        page_size=20,
        status="success",
        agent_pool="research",
        tool_pool="web",
        model_id="deepseek-chat",
        key_id="key-1",
    )

    assert result["paginator"]["total_record"] == 1
    assert result["list"][0]["routing_decision"]["intent"] == "general_qa"
    assert result["list"][0]["user_query"] == "帮我分析市场"
    assert result["list"][0]["invoke_from"] == "web"
    assert result["list"][0]["task_classification"] == {"complexity": "complex"}
    assert result["list"][0]["model_selection"] == {"model_id": "deepseek-chat"}
    assert result["list"][0]["agent_pool_hits"] == [{"pool": "research"}]
    assert result["list"][0]["tool_pool_hits"] == [{"pool": "web"}]
    assert result["list"][0]["key_usage"] == {"key_id": "key-1"}
    assert result["list"][0]["cost_summary"] == {"total_credits": 3}
    assert result["list"][0]["latency_ms"] == 1200
    assert result["list"][0]["fallback_reason"] == "quota_exhausted"
    assert result["list"][0]["redaction_enabled"] is True


class _ChainQueryStub:
    """支持 filter/group_by/order_by/limit/offset/select_from 链式的查询 stub。"""

    def __init__(self, *, first_result=None, all_result=None, scalar_result=None, count_result=None):
        self._first_result = first_result
        self._all_result = all_result
        self._scalar_result = scalar_result
        self._count_result = count_result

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

    def select_from(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._first_result

    def all(self):
        return self._all_result if self._all_result is not None else []

    def scalar(self):
        return self._scalar_result

    def count(self):
        return self._count_result if self._count_result is not None else 0


def _row(**kwargs):
    return SimpleNamespace(**kwargs)


def test_normalize_window_accepts_timestamps_strings_and_datetimes():
    from datetime import UTC, datetime

    service = RoutingLogService(db=None)

    start_dt, end_dt = service._normalize_window(0, "")
    assert start_dt is None
    assert end_dt is None

    start_dt, end_dt = service._normalize_window("1700000000", "bad-value")
    assert end_dt is None
    assert start_dt is not None
    assert start_dt.tzinfo is None
    assert int(start_dt.replace(tzinfo=UTC).timestamp()) == 1700000000

    raw = datetime(2026, 5, 1, tzinfo=UTC)
    start_dt, end_dt = service._normalize_window(raw, None)
    assert start_dt == raw.astimezone(UTC).replace(tzinfo=None)
    assert end_dt is None


def test_normalize_dimension_value_folds_empty_to_unknown():
    service = RoutingLogService(db=None)
    assert service._normalize_dimension_value("") == "unknown"
    assert service._normalize_dimension_value(None) == "unknown"
    assert service._normalize_dimension_value("  ") == "unknown"
    assert service._normalize_dimension_value("success") == "success"


def test_stats_overview_assembles_aggregates_and_status_breakdown():
    session = SimpleNamespace(
        query=lambda *_a, **_k: _ChainQueryStub(first_result=_row(
            total_count=10,
            success_count=8,
            fallback_count=1,
            total_credits=120,
            avg_latency_ms=300.0,
            agent_pool_hit_rate=0.5,
            tool_pool_hit_rate=0.4,
        ))
    )
    # 第二个 query（status_rows）来自 status query .group_by().all()
    calls = []

    def fake_query(*_a, **_k):
        calls.append(len(calls))
        if len(calls) == 1:
            return _ChainQueryStub(first_result=_row(
                total_count=10,
                success_count=8,
                fallback_count=1,
                total_credits=120,
                avg_latency_ms=300.0,
                agent_pool_hit_rate=0.5,
                tool_pool_hit_rate=0.4,
            ))
        return _ChainQueryStub(all_result=[
            _row(status="success", count=8, credits=100),
            _row(status="fallback", count=1, credits=20),
        ])

    service = RoutingLogService(db=SimpleNamespace(session=SimpleNamespace(query=fake_query)))

    result = service.stats_overview(start_at=None, end_at=None)
    assert result["total_count"] == 10
    assert result["success_count"] == 8
    assert result["fallback_count"] == 1
    assert result["success_rate"] == 0.8
    assert result["fallback_rate"] == 0.1
    assert result["total_credits"] == 120
    assert result["by_status"]["success"]["count"] == 8
    assert result["by_status"]["success"]["credits"] == 100
    assert "unknown" not in result["by_status"]


def test_distribution_assembles_items_with_percentage():
    def fake_query(*_a, **_k):
        calls.append(len(calls))
        if len(calls) == 1:
            return _ChainQueryStub(all_result=[
                _row(name="deep_thinking", count=6, credits=60, avg_latency_ms=800.0),
                _row(name="single_agent", count=3, credits=9, avg_latency_ms=100.0),
            ])
        return _ChainQueryStub(first_result=_row(total=10))

    calls = []
    service = RoutingLogService(db=SimpleNamespace(session=SimpleNamespace(query=fake_query)))

    result = service.distribution(dimension="execution_mode", start_at=None, end_at=None)
    assert result["dimension"] == "execution_mode"
    assert result["total_count"] == 10
    assert len(result["items"]) == 2
    assert result["items"][0]["name"] == "deep_thinking"
    assert result["items"][0]["count"] == 6
    assert result["items"][0]["percentage"] == 60.0
    assert result["items"][1]["percentage"] == 30.0


def test_trend_returns_points_with_utc_timestamps():
    from datetime import datetime, UTC

    ts = datetime(2026, 6, 1, tzinfo=UTC).replace(tzinfo=None)
    service = RoutingLogService(db=SimpleNamespace(session=SimpleNamespace(
        query=lambda *_a, **_k: _ChainQueryStub(all_result=[
            _row(ts=ts, request_count=5, success_count=4, fallback_count=1,
                 total_credits=40, avg_latency_ms=250.0),
        ])
    )))

    result = service.trend(granularity="day", start_at=None, end_at=None)
    assert result["granularity"] == "day"
    assert len(result["points"]) == 1
    point = result["points"][0]
    assert point["request_count"] == 5
    assert point["success_count"] == 4
    assert point["fallback_count"] == 1
    assert point["total_credits"] == 40
    assert point["avg_latency_ms"] == 250.0
    assert point["timestamp"] == int(ts.replace(tzinfo=UTC).timestamp())


def test_create_pending_normalizes_blank_message_id_to_none(monkeypatch):
    """message_id 为空串时必须归一为 None。

    历史缺陷：RequestContextBuilder 把缺失的 message_id 转成空串，直传 uuid 列会抛
    `InvalidTextRepresentation: invalid input syntax for type uuid: ""` —— 整条 routing_log
    创建失败并打出堆栈 warning（无 message_id 的决策在路由日志里整段空白）。
    """
    captured: dict = {}

    def _fake_create(_model, **fields):
        captured.update(fields)
        return SimpleNamespace(id="log-1")

    service = RoutingLogService(db=SimpleNamespace())
    monkeypatch.setattr(service, "create", _fake_create)

    service.create_pending(account_id="acc-1", user_query="q", message_id="   ")
    assert captured["message_id"] is None

    service.create_pending(account_id="acc-1", user_query="q", message_id="25176a33-5454-4ca7-b762-85853a4e98fe")
    assert captured["message_id"] == "25176a33-5454-4ca7-b762-85853a4e98fe"


class _RecordingQueryStub(_QueryStub):
    def __init__(self, *, count_result=0, all_result=None, record=None):
        super().__init__(count_result=count_result, all_result=all_result)
        self.record = record if record is not None else {}

    def offset(self, value):
        self.record["offset"] = value
        return self

    def limit(self, value):
        self.record["limit"] = value
        return self

    def filter(self, *criteria, **_kwargs):
        self.record.setdefault("filters", []).extend(criteria)
        return self


def test_page_clamps_negative_page_and_page_size():
    """负页码/超大 page_size 一律归一，不产生负 offset 或 MB 级单页响应。"""
    record = {}
    service = RoutingLogService(
        db=_fake_db(
            _SessionStub([
                _RecordingQueryStub(count_result=480),
                _RecordingQueryStub(all_result=[], record=record),
            ])
        )
    )

    result = service.page(page=-3, page_size=100000)

    assert result["paginator"]["current_page"] == 1
    assert result["paginator"]["page_size"] == 50
    assert record["offset"] == 0
    assert record["limit"] == 50

    result = service.page(page=0, page_size=0)
    assert result["paginator"]["current_page"] == 1
    assert result["paginator"]["page_size"] == 1


def _heavy_log():
    return SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        message_id=uuid4(),
        routing_decision={
            "execution_mode": "single_agent",
            "intent": "查询用户本人的手机号",
            "recommended_model_tier": "1",
            "reason": "tool match",
            "task_plan_summary": {"long": "x" * 100},
            "tool_subset": {
                "selection_reason": "ranked",
                "matched_count": 3,
                "selected_tools": [{"name": "web_search"}, {"name": "todo"}],
                "backup_tools": [{"name": f"t{i}"} for i in range(300)],
                "tool_catalog": [{"name": f"c{i}"} for i in range(200)],
                "capability_index": [],
            },
            "agent_subset": {
                "source": "conductor",
                "selected_agents": [
                    {"task_id": "t1", "agent_pool": "general", "model_tier": "2", "description": "x" * 500},
                ],
            },
        },
        agent_candidates=[{"task_id": "t1", "agent_id": "a1", "agent_pool": "general", "description": "x" * 500}],
        filtered_out_agents=[],
        tool_candidates=[{"name": "web_search", "source_type": "builtin", "score": 0.9, "description": "x" * 500}],
        filtered_out_tools=[],
        knowledge_hits=[],
        billing_events=[],
        invoke_from="InvokeFrom.ASSISTANT_AGENT",
        user_query="你好",
        task_classification={},
        model_selection={"model_id": "m1"},
        agent_pool_hits=[{"agent_pool": "general"}],
        tool_pool_hits=[{"metadata": {"tool_pool": "builtin"}}],
        key_usage={},
        cost_summary={"estimated_credits": 3},
        latency_ms=100,
        fallback_reason="",
        redaction_enabled=False,
        retention_expires_at=None,
        status="success",
        created_at=None,
    )


def test_list_serialization_trims_heavy_decision_fields():
    data = RoutingLogService._serialize(_heavy_log())

    decision = data["routing_decision"]
    assert "task_plan_summary" not in decision
    # tool_subset 只保留计数与前 N 名称，backup_tools/tool_catalog 明细被移除
    assert decision["tool_subset"]["backup_tool_count"] == 300
    assert decision["tool_subset"]["tool_catalog_count"] == 200
    assert decision["tool_subset"]["selected_tool_names"] == ["web_search", "todo"]
    assert "backup_tools" not in decision["tool_subset"]
    # agent_subset 只留池/档位，丢弃长描述
    assert decision["agent_subset"]["agents"] == [
        {"task_id": "t1", "agent_pool": "general", "model_tier": "2"}
    ]
    # 候选列表裁剪白名单
    assert data["agent_candidates"][0] == {
        "task_id": "t1", "agent_id": "a1", "agent_pool": "general",
    }
    assert data["tool_candidates"][0] == {
        "name": "web_search", "source_type": "builtin", "score": 0.9,
    }
    # 历史枚举 repr 归一
    assert data["invoke_from"] == "assistant_agent"


def test_detail_serialization_keeps_full_payload():
    data = RoutingLogService._serialize(_heavy_log(), detail=True)

    assert data["routing_decision"]["task_plan_summary"] == {"long": "x" * 100}
    assert len(data["routing_decision"]["tool_subset"]["backup_tools"]) == 300
    assert data["routing_decision"]["agent_subset"]["selected_agents"][0]["description"] == "x" * 500


def test_detail_returns_none_when_missing():
    service = RoutingLogService(db=_fake_db(_SessionStub([_QueryStub(all_result=[])])))
    service.db.session.query = lambda *_a, **_k: SimpleNamespace(
        filter=lambda *_a, **_k: SimpleNamespace(first=lambda: None)
    )
    assert service.detail(uuid4()) is None


def test_distribution_rejects_unsupported_dimension():
    service = RoutingLogService(db=None)
    import pytest

    with pytest.raises(ValueError):
        service.distribution(dimension="bogus")
    with pytest.raises(ValueError):
        service.distribution(dimension="provider/bogus")


def test_dimension_expressions_cover_all_supported_dimensions():
    service = RoutingLogService(db=None)
    for dimension in (
        "status", "invoke_from", "execution_mode", "intent", "model_tier",
        "complexity", "model", "agent_pool", "tool_pool", "source",
    ):
        expr = service._dimension_expression(dimension)
        assert expr is not None


def test_invoke_from_filter_normalizes_legacy_enum_repr():
    service = RoutingLogService(db=None)
    captured = {}

    class _Q:
        def filter(self, criterion):
            captured["criterion"] = criterion
            return self

    class _Session:
        def query(self, *_a, **_k):
            return _Q()

    service.db = SimpleNamespace(session=_Session())
    service._filtered_query(
        account_id=None, status=None, agent_id=None, agent_pool=None,
        tool_name=None, tool_pool=None, model_id=None, key_id=None,
        invoke_from="InvokeFrom.ASSISTANT_AGENT",
    )
    # 归一化表达式 == 'assistant_agent'（历史 repr 与规范代码折到同一维度）
    criterion = captured["criterion"]
    assert getattr(criterion.right, "value", None) == "assistant_agent"
    assert "InvokeFrom.%" in str(criterion.left)


def test_parse_window_accepts_epoch_and_iso_strings():
    from datetime import datetime

    epoch = RoutingLogService._parse_window_value("1700000000")
    assert epoch is not None and int(epoch.replace(tzinfo=__import__("datetime").UTC).timestamp()) == 1700000000
    iso = RoutingLogService._parse_window_value("2026-10-01")
    assert iso == datetime(2026, 10, 1)
    assert RoutingLogService._parse_window_value("bad-value") is None


def test_pool_filters_use_real_jsonb_keys():
    """agent_pool/tool_pool 过滤必须命中真实数据键（历史实现查不存在的 `pool` 恒 0 行）。"""
    service = RoutingLogService(db=None)
    captured = {"criteria": []}

    class _Q:
        def filter(self, criterion):
            captured["criteria"].append(criterion)
            return self

    class _Session:
        def query(self, *_a, **_k):
            return _Q()

    service.db = SimpleNamespace(session=_Session())
    service._filtered_query(
        account_id=None, status=None, agent_id=None, agent_pool="general",
        tool_name=None, tool_pool="skill", model_id=None, key_id=None,
    )
    leaves = []
    for criterion in captured["criteria"]:
        leaves.extend(getattr(criterion, "clauses", [criterion]))
    sql = " ".join(str(leaf) for leaf in leaves)
    values = [getattr(leaf.right, "value", None) for leaf in leaves]
    assert "agent_pool_hits" in sql
    assert "tool_pool_hits" in sql
    assert [{"agent_pool": "general"}] in values
    assert [{"source_type": "skill"}] in values
    assert [{"metadata": {"tool_pool": "skill"}}] in values
