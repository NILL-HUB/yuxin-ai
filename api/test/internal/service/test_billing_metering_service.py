from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from internal.core.billing.pricing_engine import PricingEngine
from internal.entity.billing_metering_entity import BillingEventType, BillingUsageDelta
from internal.service.billing_metering_service import (
    BillingMetering,
    BillingUsageAggregator,
)


def test_usage_delta_should_dump_sse_payload_with_metadata():
    delta = BillingUsageDelta(
        event_type=BillingEventType.DELTA.value,
        task_id=str(uuid4()),
        source_type="model",
        source_name="deepseek-chat",
        delta_credits=3,
        total_credits=8,
        reason="answer_tokens",
        metadata={"input_tokens": 100, "output_tokens": 200},
    )

    assert delta.to_sse() == {
        "event": "billing_delta",
        "source_type": "model",
        "source_name": "deepseek-chat",
        "delta_credits": 3,
        "total_credits": 8,
        "reason": "answer_tokens",
        "metadata": {"input_tokens": 100, "output_tokens": 200},
    }


def test_aggregator_should_emit_started_delta_summary_and_final():
    task_id = str(uuid4())
    aggregator = BillingUsageAggregator(task_id=task_id)

    started = aggregator.started()
    first_delta = aggregator.delta("model", "deepseek-chat", 3, reason="tokens")
    second_delta = aggregator.delta("tool", "search", 2, reason="tool_call")
    summary = aggregator.summary()
    final = aggregator.final()

    assert started.event_type == BillingEventType.STARTED.value
    assert first_delta.total_credits == 3
    assert second_delta.total_credits == 5
    assert summary.to_sse()["total_credits"] == 5
    assert final.to_sse()["event"] == BillingEventType.FINAL.value


def test_aggregator_should_emit_cancelled_with_current_cost_only():
    task_id = str(uuid4())
    aggregator = BillingUsageAggregator(task_id=task_id)
    aggregator.delta("model", "deepseek-chat", 4, reason="tokens")

    cancelled = aggregator.cancelled(reason="user_stop")

    assert cancelled.to_sse() == {
        "event": "billing_cancelled",
        "total_credits": 4,
        "reason": "user_stop",
        "pending_phases": [],
    }


def test_aggregator_should_emit_cancelled_with_pending_phases():
    task_id = str(uuid4())
    aggregator = BillingUsageAggregator(task_id=task_id)
    aggregator.delta("model", "deepseek-chat", 4, reason="tokens")

    cancelled = aggregator.cancelled(
        reason="user_stop",
        pending_phases=["工具调用", "结果合成"],
    )

    assert cancelled.to_sse() == {
        "event": "billing_cancelled",
        "total_credits": 4,
        "reason": "user_stop",
        "pending_phases": ["工具调用", "结果合成"],
    }


def test_aggregator_should_convert_token_usage_to_credits():
    task_id = str(uuid4())
    aggregator = BillingUsageAggregator(task_id=task_id, credits_per_1k_tokens=2)

    event = aggregator.model_tokens(
        "deepseek-chat",
        model_id="deepseek-chat",
        input_tokens=500,
        output_tokens=1000,
        reason="model_tokens",
    )

    assert event.delta_credits == 3
    assert event.total_credits == 3
    assert event.metadata == {
        "model_id": "deepseek-chat",
        "input_tokens": 500,
        "cached_input_tokens": 0,
        "output_tokens": 1000,
    }


def test_aggregator_model_tokens_records_model_detail():
    aggregator = BillingUsageAggregator(
        task_id="task-1",
        pricing_engine=PricingEngine(
            session=None,
            configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
        ),
    )
    event = aggregator.model_tokens(
        "direct_answer",
        model_id="model-1",
        input_tokens=1500,
        output_tokens=500,
        reason="test",
    )
    assert event.metadata["model_id"] == "model-1"
    assert event.metadata["input_tokens"] == 1500
    assert event.metadata["output_tokens"] == 500


def test_model_tokens_passes_cache_and_moment_into_event_buf():
    from datetime import UTC, datetime

    pricing_engine = MagicMock()
    pricing_engine.plan_usage.return_value = SimpleNamespace(
        sell_credits=9,
        price_tier="peak",
        # BillingPlan 的完整契约字段（按次计价分支会读这三个）
        billing_basis="model_price",
        quantity=0,
        unit="",
    )
    aggregator = BillingUsageAggregator(
        task_id="task-1", pricing_engine=pricing_engine
    )
    moment = datetime(2026, 8, 31, 2, 0, tzinfo=UTC)

    event = aggregator.model_tokens(
        "direct_answer",
        model_id="m1",
        input_tokens=1000,
        cached_input_tokens=700,
        output_tokens=300,
        reason="r",
        moment=moment,
    )

    buf = aggregator.usage_event_buf[0]
    assert buf["input_tokens"] == 300
    assert buf["cached_input_tokens"] == 700
    assert buf["output_tokens"] == 300
    assert "price_tier" in buf
    assert buf["price_tier"] == "peak"
    assert buf["moment"] == moment
    assert event.delta_credits == 9
    assert event.metadata == {
        "model_id": "m1",
        "input_tokens": 300,
        "cached_input_tokens": 700,
        "output_tokens": 300,
    }
    pricing_engine.plan_usage.assert_called_once_with(
        "m1",
        input_tokens=1000,
        output_tokens=300,
        cached_input_tokens=700,
        moment=moment,
        # 2026-10-19：按次计价需要计量次数，按 token 模型固定 1（不影响计价）
        quantity=1,
    )


def test_metering_should_record_events_and_keep_current_total():
    task_id = str(uuid4())
    metering = BillingMetering(task_id=task_id)

    metering.started()
    metering.delta("model", "deepseek-chat", 2, reason="tokens")
    metering.delta("tool", "search", 5, reason="tool_call")

    assert metering.total_credits == 7
    assert [event.event_type for event in metering.events] == [
        BillingEventType.STARTED.value,
        BillingEventType.DELTA.value,
        BillingEventType.DELTA.value,
    ]


def test_final_with_reply_service_persists_events_and_settles():
    aggregator = BillingUsageAggregator(task_id="task-1")
    aggregator.account_id = "account-1"
    aggregator.model_tokens(
        "direct_answer",
        model_id="m1",
        input_tokens=1500,
        output_tokens=500,
        reason="r",
    )

    persisted = []
    settled = []
    aggregator.final(
        reconciliation_service=SimpleNamespace(
            persist_event=lambda **kw: persisted.append(kw),
            settle=lambda **kw: settled.append(kw),
        )
    )

    assert aggregator.usage_event_buf
    assert len(persisted) == 1
    assert persisted[0]["model_id"] == "m1"
    assert persisted[0]["source_type"] == "direct_answer"
    assert persisted[0]["input_tokens"] == 1500
    assert persisted[0]["output_tokens"] == 500
    assert persisted[0]["estimated_credits"] == 2
    assert persisted[0]["billing_basis"] == "provider_usage"
    assert persisted[0]["is_estimated"] is False
    assert settled[0]["task_id"] == "task-1"
    assert settled[0]["account_id"] == "account-1"


def test_final_reports_actually_charged_credits():
    """billing_final 必须回传**实际扣减额**，而不是写死 0。

    2026-10-08 实测：DB 已扣 5 算力（三笔流水），但界面「本次消耗 / 会话累计消耗」
    显示 0 —— 根因就是 final 事件的 delta_credits 恒为 0，前端只读 final。
    """
    credit_service = MagicMock()
    credit_service.consume_for_feature.return_value = {
        "amount": -5,
        "actual_compute_units": 5,
        "insufficient": False,
    }
    aggregator = BillingUsageAggregator(
        task_id="task-charged", credit_service=credit_service, feature_key="assistant_agent"
    )
    aggregator.account_id = "account-1"
    aggregator.model_tokens(
        "assistant_agent",
        model_id="m1",
        input_tokens=5000,
        output_tokens=2000,
        reason="r",
    )

    final = aggregator.final()

    assert final.delta_credits == 5
    assert final.total_credits == 5
    assert final.to_sse()["delta_credits"] == 5


def test_final_falls_back_to_idempotent_amount_when_units_missing():
    """幂等命中路径只回 amount（负数）：仍要取到实扣额，不能退化成 0。"""
    credit_service = MagicMock()
    credit_service.consume_for_feature.return_value = {"amount": -3, "idempotent": True}
    aggregator = BillingUsageAggregator(
        task_id="task-idem", credit_service=credit_service, feature_key="assistant_agent"
    )
    aggregator.account_id = "account-1"
    aggregator.model_tokens(
        "assistant_agent", model_id="m1", input_tokens=100, output_tokens=100, reason="r"
    )

    assert aggregator.final().delta_credits == 3


def test_final_keeps_estimate_when_charging_skipped():
    """未扣费（无 credit_service/account_id，或系统承担）时不谎报消耗。"""
    aggregator = BillingUsageAggregator(task_id="task-free")
    aggregator.delta("model", "m1", 7, reason="estimate")

    final = aggregator.final()

    assert final.delta_credits == 0
    assert final.total_credits == 7  # 估算累计保留在 total，delta 表示「本次实扣 0」


def test_final_without_reply_service_keeps_legacy_behavior():
    aggregator = BillingUsageAggregator(task_id="task-1")
    aggregator.account_id = "account-1"
    aggregator.model_tokens(
        "direct_answer",
        model_id="m1",
        input_tokens=100,
        output_tokens=50,
        reason="r",
    )

    final = aggregator.final()

    assert final.event_type == BillingEventType.FINAL.value
    assert aggregator.usage_event_buf


def test_final_should_pass_feature_key_and_token_count_to_consume():
    credit_service = MagicMock()
    aggregator = BillingUsageAggregator(
        task_id="task-1", credit_service=credit_service, feature_key="direct_answer"
    )
    aggregator.account_id = "account-1"
    aggregator.model_tokens(
        "direct_answer",
        model_id="m1",
        input_tokens=500,
        output_tokens=500,
        reason="r",
    )
    aggregator.model_tokens(
        "direct_answer",
        model_id="m1",
        input_tokens=250,
        output_tokens=250,
        reason="r",
    )

    aggregator.final()

    assert aggregator.total_tokens == 1500
    # 2026-09：同任务同模型的多笔调用先合并 token 再一次精确计费（一次 ceil），
    # 避免每笔独立 ceil 把不足 1 算力的小调用重复进位造成系统性多收。
    assert credit_service.consume_for_feature.call_count == 1
    first_call = credit_service.consume_for_feature.call_args_list[0].kwargs
    assert first_call["account_id"] == "account-1"
    assert first_call["feature_key"] == "direct_answer"
    assert first_call["token_count"] == 1500
    assert first_call["model_id"] == "m1"
    assert first_call["input_tokens"] == 750
    assert first_call["output_tokens"] == 750
    assert first_call["idempotency_key"] == "task-1:m1:merged"


def test_final_should_commit_when_real_session_present():
    session = MagicMock()
    credit_service = SimpleNamespace(session=session)
    aggregator = BillingUsageAggregator(
        task_id="task-1", credit_service=credit_service
    )
    aggregator.account_id = "account-1"
    aggregator.model_tokens(
        "direct_answer", model_id="m1", input_tokens=1000, output_tokens=0, reason="r",
    )

    aggregator.final()

    session.commit.assert_called_once()


def test_final_should_skip_commit_when_disabled():
    session = MagicMock()
    credit_service = SimpleNamespace(session=session)
    aggregator = BillingUsageAggregator(
        task_id="task-1", credit_service=credit_service, _should_commit=False
    )
    aggregator.account_id = "account-1"
    aggregator.model_tokens(
        "direct_answer", model_id="m1", input_tokens=1000, output_tokens=0, reason="r",
    )

    aggregator.final()

    session.commit.assert_not_called()


def test_final_should_not_commit_without_real_session():
    # fake reconciliation_service（无 session 属性）不应触发 commit
    aggregator = BillingUsageAggregator(task_id="task-1")
    aggregator.account_id = "account-1"
    aggregator.model_tokens(
        "direct_answer", model_id="m1", input_tokens=100, output_tokens=50, reason="r",
    )

    aggregator.final(
        reconciliation_service=SimpleNamespace(
            persist_event=lambda **kw: None,
            settle=lambda **kw: None,
        )
    )


def test_final_precharges_at_real_model_price_when_engine_injected():
    # B2：注入 pricing_engine 后 final 应把每条 usage 明细按模型精确计价预扣，
    # 透传 model_id/input/output 到 credit_service，而非笼统按 1:1 全局汇率。
    credit_service = MagicMock()
    pricing_engine = MagicMock()
    pricing_engine.plan_usage.return_value = SimpleNamespace(
        sell_credits=9,
        price_tier="peak",
        billing_basis="model_price",
        quantity=0,
        unit="",
    )
    aggregator = BillingUsageAggregator(
        task_id="task-1",
        credit_service=credit_service,
        pricing_engine=pricing_engine,
        _should_commit=False,
    )
    aggregator.account_id = "account-1"
    aggregator.model_tokens(
        "direct_answer",
        model_id="m1",
        input_tokens=1000,
        cached_input_tokens=700,
        output_tokens=300,
        reason="r",
    )

    aggregator.final()

    call = credit_service.consume_for_feature.call_args_list[0].kwargs
    assert call["account_id"] == "account-1"
    assert call["model_id"] == "m1"
    # 未命中 300 + 缓存 700 + 输出 300 = 1300（usage_event_buf 拆分口径）
    assert call["input_tokens"] == 300
    assert call["cached_input_tokens"] == 700
    assert call["output_tokens"] == 300
    assert call["token_count"] == 1300
    assert call["idempotency_key"] == "task-1:m1:merged"
    pricing_engine.plan_usage.assert_called_once()


# ── 按次计价并入消息计费（2026-10-19 修复） ──────────────────────────────
#
# 历史缺陷：$final() 只挑 token>0 的事件按 model_id 合并 token 结算 →
# ① 按次模型（尤其不回报 usage 的供应商）**完全不扣费**；
# ② 即使有 token，多次调用也被合并成一次（少收 N-1 次）。

def test_model_tokens_records_per_call_basis_and_quantity():
    pricing_engine = MagicMock()
    pricing_engine.plan_usage.return_value = SimpleNamespace(
        sell_credits=2, price_tier=None, billing_basis="per_call", quantity=1, unit="call"
    )
    aggregator = BillingUsageAggregator(task_id="task-1", pricing_engine=pricing_engine)
    aggregator.model_tokens("web_search", model_id="m-call", input_tokens=0, output_tokens=0, reason="r")
    event = aggregator.usage_event_buf[-1]
    assert event["billing_basis"] == "per_call"
    assert event["quantity"] == 1
    assert event["unit"] == "call"


def test_final_charges_per_call_by_call_count_even_without_tokens():
    credit_service = MagicMock()
    credit_service.consume_for_feature.return_value = {"consumed": True}
    pricing_engine = MagicMock()
    pricing_engine.plan_usage.return_value = SimpleNamespace(
        sell_credits=2, price_tier=None, billing_basis="per_call", quantity=1, unit="call"
    )
    aggregator = BillingUsageAggregator(
        task_id="task-1",
        credit_service=credit_service,
        pricing_engine=pricing_engine,
        account_id="account-1",
        _should_commit=False,
    )
    # 三次按次调用、完全没有 token（供应商不回报 usage 的情况）
    for _ in range(3):
        aggregator.model_tokens("web_search", model_id="m-call", input_tokens=0, output_tokens=0, reason="r")
    aggregator.final()

    credit_service.consume_for_feature.assert_called_once()
    kwargs = credit_service.consume_for_feature.call_args.kwargs
    assert kwargs["quantity"] == 3, "按次计费必须按实际调用次数结算"
    assert kwargs["model_id"] == "m-call"
    assert kwargs["token_count"] == 0


def test_final_does_not_merge_per_call_with_token_models():
    credit_service = MagicMock()
    credit_service.consume_for_feature.return_value = {"consumed": True}
    pricing_engine = MagicMock()
    # 第一次是 token 模型，第二次是按次模型
    pricing_engine.plan_usage.side_effect = [
        SimpleNamespace(sell_credits=5, price_tier=None, billing_basis="model_price", quantity=0, unit=""),
        SimpleNamespace(sell_credits=2, price_tier=None, billing_basis="per_call", quantity=1, unit="call"),
    ]
    aggregator = BillingUsageAggregator(
        task_id="task-1",
        credit_service=credit_service,
        pricing_engine=pricing_engine,
        account_id="account-1",
        _should_commit=False,
    )
    aggregator.model_tokens("chat", model_id="m-chat", input_tokens=100, output_tokens=50, reason="r")
    aggregator.model_tokens("search", model_id="m-call", input_tokens=0, output_tokens=0, reason="r")
    aggregator.final()

    assert credit_service.consume_for_feature.call_count == 2, "两条计费口径必须各自结算"
    models = [c.kwargs["model_id"] for c in credit_service.consume_for_feature.call_args_list]
    assert set(models) == {"m-chat", "m-call"}
