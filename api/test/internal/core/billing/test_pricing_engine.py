import logging
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from internal.core.billing.pricing_engine import PricingEngine, BillingPlan


def _model(price=Decimal("0"), in_price=Decimal("1.200000"), out_price=Decimal("4.800000"),
           in_cost=Decimal("0.009000"), out_cost=Decimal("0.036000")):
    return SimpleNamespace(
        input_price_per_1k_tokens=in_price,
        output_price_per_1k_tokens=out_price,
        price_per_1k_tokens=price,
        input_cost_per_1k_tokens=in_cost,
        output_cost_per_1k_tokens=out_cost,
        model_name="gpt-test",
        peak_valley_enabled=False,
        cache_pricing_enabled=False,
        peak_windows=[],
        input_cached_price_per_1k_tokens=Decimal("0"),
        input_cached_cost_per_1k_tokens=Decimal("0"),
        peak_input_price_per_1k_tokens=Decimal("0"),
        peak_output_price_per_1k_tokens=Decimal("0"),
        peak_input_cached_price_per_1k_tokens=Decimal("0"),
        peak_input_cost_per_1k_tokens=Decimal("0"),
        peak_output_cost_per_1k_tokens=Decimal("0"),
        peak_input_cached_cost_per_1k_tokens=Decimal("0"),
        valley_input_price_per_1k_tokens=Decimal("0"),
        valley_output_price_per_1k_tokens=Decimal("0"),
        valley_input_cached_price_per_1k_tokens=Decimal("0"),
        valley_input_cost_per_1k_tokens=Decimal("0"),
        valley_output_cost_per_1k_tokens=Decimal("0"),
        valley_input_cached_cost_per_1k_tokens=Decimal("0"),
    )


def _engine(model=None, credits_per_1k=1, credits_per_yuan=100):
    session = SimpleNamespace(
        query=lambda cls: SimpleNamespace(
            filter=lambda *a, **k: SimpleNamespace(one_or_none=lambda: model)
        ),
    )
    configs = {"credits_per_1k_tokens": credits_per_1k, "credits_per_yuan": credits_per_yuan}
    return PricingEngine(session=session, configs=configs)


def test_plan_usage_sell_and_cost_and_margin():
    engine = _engine(model=_model())
    plan = engine.plan_usage("model-1", input_tokens=1500, output_tokens=500)
    # 售价=人民币元/1k（in 1.2 / out 4.8）：金额 = 1500×1.2 + 500×4.8 = 4200 元
    # 扣费算力 = ceil(4200/1000×100) = ceil(420) = 420
    assert plan.sell_credits == 420
    # 成本金额 = 1500×0.009 + 500×0.036 = 31.5 元 → ceil(31.5/1000×100) = ceil(3.15) = 4
    assert plan.cost_credits == 4
    assert plan.margin_credits == 416
    assert plan.billing_basis == "model_price"


def test_plan_usage_fallback_to_global_rate_when_no_price():
    engine = _engine(model=_model(in_price=Decimal("0"), out_price=Decimal("0"), price=Decimal("0")))
    plan = engine.plan_usage("model-1", input_tokens=1500, output_tokens=500)
    assert plan.sell_credits == 2  # ceil(2000*1/1000)
    assert plan.billing_basis == "global_rate"


def test_plan_usage_zero_tokens_returns_zero():
    engine = _engine(model=_model())
    plan = engine.plan_usage("model-1", input_tokens=0, output_tokens=0)
    assert plan.sell_credits == 0
    assert plan.cost_credits == 0


def test_model_missing_falls_back_to_global_rate():
    engine = _engine(model=None)
    plan = engine.plan_usage("model-missing", input_tokens=1000, output_tokens=0)
    assert plan.sell_credits == 1
    assert plan.billing_basis == "global_rate"


def test_noop_constructor_with_configs_and_model():
    # 无 session、纯 configs 注入（Flash/无 DB 环境的轻量用法）
    engine = PricingEngine(
        session=None,
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    plan = engine.plan_usage(None, input_tokens=1000, output_tokens=0)
    assert plan.sell_credits == 1
    assert plan.billing_basis == "global_rate"


# ---------------------------------------------------------------------------
# _load_model 修复：非 UUID model_id（模型名）按 model_name 匹配，
# 且查询错误经 SAVEPOINT 回滚，绝不毒化外层事务
# ---------------------------------------------------------------------------


class _RecorderQuery:
    def __init__(self, session):
        self.session = session

    def filter(self, condition):
        self.session.filter_conditions.append(str(condition))
        return self

    def one_or_none(self):
        if self.session.fail_with is not None:
            raise self.session.fail_with
        return self.session.model


class _NestedCM:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            self.session.rollbacks += 1
        return True


class _RecorderSession:
    """模拟真实 SQLAlchemy session：记录 filter 条件、支持 begin_nested。"""

    def __init__(self, model=None, fail_with=None):
        self.model = model
        self.fail_with = fail_with
        self.filter_conditions = []
        self.rollbacks = 0

    def query(self, cls):
        return _RecorderQuery(self)

    def begin_nested(self):
        return _NestedCM(self)


def test_non_uuid_model_id_should_query_by_model_name():
    session = _RecorderSession(model=_model())
    engine = PricingEngine(
        session=session,
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    plan = engine.plan_usage("deepseek-v4-flash", input_tokens=1000, output_tokens=0)

    assert len(session.filter_conditions) == 1
    assert "model_name" in session.filter_conditions[0]
    assert "resource_pool_config.id" not in session.filter_conditions[0]
    assert plan.billing_basis == "model_price"
    assert plan.sell_credits == 120  # ceil(1000×1.2/1000×100) = ceil(120) = 120


def test_uuid_model_id_should_query_by_pool_config_id():
    session = _RecorderSession(model=_model())
    engine = PricingEngine(
        session=session,
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    plan = engine.plan_usage(str(uuid4()), input_tokens=1000, output_tokens=0)

    assert len(session.filter_conditions) == 1
    assert "resource_pool_config.id" in session.filter_conditions[0]


def test_model_query_error_should_rollback_savepoint_and_not_poison():
    # Postgres 对 UUID 列做类型转换报错（invalid input syntax for type uuid）
    # 的场景：_load_model 必须回滚 SAVEPOINT，外层事务保持可用、走全局兜底
    session = _RecorderSession(model=None, fail_with=RuntimeError("invalid input syntax for type uuid"))
    engine = PricingEngine(
        session=session,
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    plan = engine.plan_usage("deepseek-v4-flash", input_tokens=2000, output_tokens=0)

    assert plan.billing_basis == "global_rate"
    assert plan.sell_credits == 2
    assert session.rollbacks == 1
    # savepoint 回滚后外层事务仍可用：再次调用不抛异常
    plan2 = engine.plan_usage("deepseek-v4-flash", input_tokens=1000, output_tokens=0)
    assert plan2.sell_credits == 1


# ---------------------------------------------------------------------------
# 峰谷档位判定 + 缓存命中拆分（Task 3：PricingEngine）
# ---------------------------------------------------------------------------


def test_plan_usage_peak_valley_selects_tier_by_moment():
    from datetime import UTC, datetime, timedelta
    from internal.core.billing.pricing_engine import PricingEngine

    model = _model()
    model.peak_valley_enabled = True
    model.peak_windows = [{"days": "0-6", "start": "09:00", "end": "18:00"}]
    model.peak_input_price_per_1k_tokens = Decimal("2.0")
    model.peak_output_price_per_1k_tokens = Decimal("6.0")
    model.valley_input_price_per_1k_tokens = Decimal("1.0")
    model.valley_output_price_per_1k_tokens = Decimal("3.0")
    # 峰档：北京 10:00 = UTC 02:00
    peak = datetime(2026, 8, 31, 2, 0, tzinfo=UTC)
    valley = datetime(2026, 8, 31, 0, 0, tzinfo=UTC)  # 北京 08:00 谷
    engine = PricingEngine(
        session=_RecorderSession(model=model),
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    plan_p = engine.plan_usage("m", input_tokens=1000, output_tokens=0, moment=peak)
    plan_v = engine.plan_usage("m", input_tokens=1000, output_tokens=0, moment=valley)
    # 售价=元/1k：1000×2.0/1000×100 = 200；谷档 1000×1.0/1000×100 = 100
    assert plan_p.sell_credits == 200
    assert plan_v.sell_credits == 100
    assert plan_p.price_tier == "peak"
    assert plan_v.price_tier == "valley"


def test_plan_usage_cache_split_prices_cached_input_lower():
    from internal.core.billing.pricing_engine import PricingEngine

    model = _model()
    model.cache_pricing_enabled = True
    model.input_cached_price_per_1k_tokens = Decimal("0.1")
    engine = PricingEngine(
        session=_RecorderSession(model=model),
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    plan = engine.plan_usage("m", input_tokens=1000, output_tokens=0, cached_input_tokens=1000)
    # 全部 1000 token 命中缓存：1000×0.1 元/1k = 100 元 → ceil(100/1000×100) = 10
    assert plan.sell_credits == 10
    assert plan.cached_input_tokens == 1000


def test_plan_usage_legacy_behavior_unchanged_when_flags_off():
    from internal.core.billing.pricing_engine import PricingEngine

    engine = PricingEngine(
        session=_RecorderSession(model=_model()),
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    plan = engine.plan_usage("model-1", input_tokens=1500, output_tokens=500)
    assert plan.sell_credits == 420
    assert plan.billing_basis == "model_price"
    assert plan.price_tier is None


def test_plan_usage_peak_falls_back_to_flat_price_when_tier_price_missing():
    """峰谷开启但峰/谷档价未配置（为 0）时回退常规价，避免按 0 计费造成漏收。"""
    from datetime import UTC, datetime
    from internal.core.billing.pricing_engine import PricingEngine

    model = _model()  # 常规：in 1.2 / out 4.8
    model.peak_valley_enabled = True
    model.peak_windows = [{"days": "0-6", "start": "09:00", "end": "18:00"}]
    engine = PricingEngine(
        session=_RecorderSession(model=model),
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    peak = datetime(2026, 8, 31, 2, 0, tzinfo=UTC)  # 北京 10:00
    plan = engine.plan_usage("m", input_tokens=1000, output_tokens=0, moment=peak)
    assert plan.price_tier == "peak"
    assert plan.sell_credits == 120  # 回退常规 1.2 元/1k
    assert plan.sell_input_per_1k == 1.2


def test_plan_usage_cache_enabled_without_cached_price_falls_back_to_input_price():
    """缓存计价开启但缓存价未配置（为 0）时回退常规输入价，避免命中缓存被按 0 计费。"""
    from internal.core.billing.pricing_engine import PricingEngine

    model = _model()  # 常规：in 1.2 / out 4.8
    model.cache_pricing_enabled = True
    engine = PricingEngine(
        session=_RecorderSession(model=model),
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    plan = engine.plan_usage("m", input_tokens=0, output_tokens=0, cached_input_tokens=1000)
    assert plan.cached_input_tokens == 1000
    assert plan.sell_credits == 120  # 回退常规输入价 1.2 元/1k
    assert plan.sell_cached_input_per_1k == 1.2


# ---------------------------------------------------------------------------
# 查询失败可观测性 + 事务隔离（真实 SQLAlchemy 行为模拟）
# ---------------------------------------------------------------------------


class _ReRaiseNestedCM:
    """模拟真实 SQLAlchemy SAVEPOINT：异常时回滚并 re-raise（而非吞掉）。"""

    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            self.session.rollbacks += 1
        return False


class _TieredRecorderSession:
    """按查询目标分类的假 session：可分别让 model / billing_config 查询失败。"""

    def __init__(self, model=None, fail_model=False, fail_config=False):
        self.model = model
        self.fail_model = fail_model
        self.fail_config = fail_config
        self.rollbacks = 0
        self.filter_conditions = []

    def query(self, cls):
        return _TieredQuery(self, cls)

    def begin_nested(self):
        return _ReRaiseNestedCM(self)


class _TieredQuery:
    def __init__(self, session, cls):
        self.session = session
        self.cls = cls

    def filter(self, condition):
        self.session.filter_conditions.append(str(condition))
        return self

    def one_or_none(self):
        if self.cls.__name__ == "ResourcePoolConfig" and self.session.fail_model:
            raise RuntimeError("model query failed (simulated, stale pool)")
        if self.cls.__name__ == "BillingConfig" and self.session.fail_config:
            raise RuntimeError("billing_config query failed (simulated)")
        return self.session.model


class _FailedTxSession:
    """模拟外层事务已 failed（InFailedSqlTransaction/PendingRollbackError）。"""

    def __init__(self):
        self.filter_conditions = []
        self.rollbacks = 0

    def query(self, cls):
        return _FailedTxQuery(self)

    def begin_nested(self):
        raise RuntimeError("PendingRollbackError: transaction already failed")


class _FailedTxQuery:
    def __init__(self, session):
        self.session = session

    def filter(self, condition):
        self.session.filter_conditions.append(str(condition))
        return self

    def one_or_none(self):
        return None


def test_model_query_error_re_raises_logs_warning_and_falls_back(caplog):
    # 查询抛异常且 savepoint 异常 re-raise（真实 SQLAlchemy 语义）：
    # 已修复代码须记 WARN、回滚 savepoint、走全局汇率兜底且不抛异常
    session = _TieredRecorderSession(model=None, fail_model=True)
    engine = PricingEngine(
        session=session,
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    with caplog.at_level(logging.WARNING):
        plan = engine.plan_usage("deepseek-v4-flash", input_tokens=2000, output_tokens=0)

    assert plan.billing_basis == "global_rate"
    assert plan.sell_credits == 2
    assert session.rollbacks == 1
    messages = [r.getMessage() for r in caplog.records]
    assert any("pricing_engine query_failed kind=model" in m for m in messages)
    assert any("pricing_engine fallback_to_global_rate" in m and "reason=model_not_found" in m for m in messages)


def test_config_query_error_isolates_savepoint_and_logs(caplog):
    # BillingConfig 查询失败只回滚自己的 savepoint，不污染外层事务：
    # 模型价格计费不受影响，且日志可见
    session = _TieredRecorderSession(model=_model(), fail_config=True)
    engine = PricingEngine(session=session)  # configs 未注入 → _config 走 DB 查询
    with caplog.at_level(logging.WARNING):
        plan = engine.plan_usage("deepseek-v4-flash", input_tokens=1000, output_tokens=0)

    assert plan.billing_basis == "model_price"
    assert plan.sell_credits == 120  # ceil(1000×1.2/1000×100) = ceil(120) = 120
    assert session.rollbacks >= 1
    assert any("pricing_engine query_failed kind=billing_config" in r.getMessage() for r in caplog.records)
    # savepoint 回滚后外层事务仍可用：再次调用不抛异常
    plan2 = engine.plan_usage("deepseek-v4-flash", input_tokens=500, output_tokens=0)
    assert plan2.sell_credits == 60  # ceil(500×1.2/1000×100) = ceil(60) = 60


def test_plan_usage_survives_failed_transaction_with_logs(caplog):
    # 外层事务已失败时 begin_nested 抛异常：修复后须兜底返回而不是把异常
    # 抛给调用方；且 savepoint_begin_failed 日志可见
    session = _FailedTxSession()
    engine = PricingEngine(
        session=session,
        configs={"credits_per_1k_tokens": 1, "credits_per_yuan": 100},
    )
    with caplog.at_level(logging.WARNING):
        plan = engine.plan_usage("deepseek-v4-flash", input_tokens=1000, output_tokens=0)

    assert plan.billing_basis == "global_rate"
    assert plan.sell_credits == 1
    assert any("pricing_engine savepoint_begin_failed" in r.getMessage() for r in caplog.records)

# ─── 按次计价（pricing_mode='per_call'，服务模态模型与搜索供应商）──────────────────

def _call_model(price_per_call=Decimal("0.010000"), cost_per_call=Decimal("0.003600"),
                model_type="web_search"):
    model = _model(in_price=Decimal("0"), out_price=Decimal("0"), price=Decimal("0"))
    model.pricing_mode = "per_call"
    model.price_per_call = price_per_call
    model.cost_per_call = cost_per_call
    model.model_type = model_type
    return model


def test_plan_usage_per_call_pricing():
    """price_per_call > 0 → 按次计价；sell = ceil(单价 × 次数 × credits_per_yuan)。"""
    engine = _engine(model=_call_model())
    plan = engine.plan_usage("search-1", input_tokens=0, output_tokens=0)
    # 0.01 元/次 × 1 × 100 = 1 算力
    assert plan.sell_credits == 1
    # 成本 0.0036 × 100 = 0.36 → ceil = 1（既有 ceil 口径，成本侧同为整数算力）
    assert plan.cost_credits == 1
    assert plan.billing_basis == "per_call"
    assert plan.quantity == 1
    assert plan.unit == "call"


def test_plan_usage_per_call_quantity_multiplier():
    """quantity>1（如一次生成多张图）按倍数计费，单位随模型类型映射。"""
    engine = _engine(model=_call_model(price_per_call=Decimal("0.100000"), model_type="image_generation"))
    plan = engine.plan_usage("img-1", input_tokens=0, output_tokens=0, quantity=3)
    # 0.1 × 3 × 100 = 30 算力
    assert plan.sell_credits == 30
    assert plan.quantity == 3
    assert plan.unit == "image"


def test_plan_usage_per_call_ignores_token_prices():
    """pricing_mode=per_call 时忽略 token 价格列（即使 token 价也配置了）。"""
    model = _model()  # token 价 in=1.2 / out=4.8
    model.pricing_mode = "per_call"
    model.price_per_call = Decimal("0.050000")
    model.cost_per_call = Decimal("0")
    model.model_type = "web_search"
    engine = _engine(model=model)
    plan = engine.plan_usage("s-1", input_tokens=10000, output_tokens=10000)
    # 若按 token 价会是 ceil((10000×1.2+10000×4.8)/1000×100)=6000；按次则 = 0.05×100 = 5
    assert plan.sell_credits == 5
    assert plan.billing_basis == "per_call"
    assert plan.input_tokens == 0
    assert plan.output_tokens == 0


def test_plan_usage_zero_per_call_falls_back_to_token_pricing():
    """pricing_mode 非 per_call → 按 token 计价（即使配置了 price_per_call）。"""
    model = _model()
    model.price_per_call = Decimal("0")
    model.cost_per_call = Decimal("0")
    model.model_type = "chat"
    engine = _engine(model=model)
    plan = engine.plan_usage("m-1", input_tokens=1500, output_tokens=500)
    assert plan.billing_basis == "model_price"
    assert plan.sell_credits == 420
    assert plan.quantity == 0
    assert plan.unit == ""


def test_plan_usage_per_call_unit_defaults_to_call():
    """未登记的按次模型类型回落 unit='call'。"""
    engine = _engine(model=_call_model(model_type="some_new_type"))
    plan = engine.plan_usage("x-1", input_tokens=0, output_tokens=0)
    assert plan.unit == "call"


def test_plan_usage_per_call_peak_valley_prices():
    """按次计价同样支持峰谷：显式 pricing_mode=per_call 时按档位取价。"""
    model = _call_model(price_per_call=Decimal("0.010000"), cost_per_call=Decimal("0.003600"))
    model.pricing_mode = "per_call"
    model.peak_valley_enabled = True
    model.peak_windows = [{"days": "0-6", "start": "09:00", "end": "18:00"}]
    model.peak_price_per_call = Decimal("0.020000")
    model.peak_cost_per_call = Decimal("0.010000")
    model.valley_price_per_call = Decimal("0.005000")
    model.valley_cost_per_call = Decimal("0.002000")
    engine = _engine(model=model)

    peak = engine.plan_usage(
        "s-1", input_tokens=0, output_tokens=0,
        moment=datetime(2026, 8, 31, 2, 0, tzinfo=UTC),
    )
    assert peak.billing_basis == "per_call"
    assert peak.price_tier == "peak"
    assert peak.sell_credits == 2  # 0.02 × 100
    assert peak.cost_credits == 1

    valley = engine.plan_usage(
        "s-1", input_tokens=0, output_tokens=0,
        moment=datetime(2026, 8, 31, 12, 0, tzinfo=UTC),
    )
    assert valley.price_tier == "valley"
    assert valley.sell_credits == 1  # 0.005 × 100 = 0.5 → ceil 1

