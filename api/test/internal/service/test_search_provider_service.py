"""search_provider_service 测试：模型池行 seed/候选、KEY 池取 key、按次计费。

依赖 model_pool_db fixture（内存 SQLite + 测试 Fernet 密钥）。
计费链路 patch CreditService.consume_units 断言参数（不实际扣费）；PricingEngine
在 sqlite 下读不到 billing_config 时回落默认汇率（credits_per_yuan=100）。
"""
from decimal import Decimal

import pytest

from internal.model.model_pool_entity import ModelKeyConfig, ModelPoolConfig
from internal.service import search_provider_service as svc
from internal.service.admin_model_pool_service import encrypt_key_value
from internal.service import resource_billing_service as rbs
from internal.service.credit_service import CreditService


@pytest.fixture(autouse=True)
def _service_uses_test_session(model_pool_db, monkeypatch):
    monkeypatch.setattr(svc, "_session", lambda: model_pool_db.session)
    # 统一计费内核使用自己的 _session；不 patch 会落到真实 PG 库。
    monkeypatch.setattr(rbs, "_session", lambda: model_pool_db.session)
    yield


def _web_search_row(model_pool_db, **overrides):
    values = dict(
        provider="bocha", model_name="web-search", display_name="博查",
        description="", tier="0", capabilities=[], model_type="web_search",
        status="active", priority=50, price_per_call=Decimal("0.020000"),
        cost_per_call=Decimal("0.003600"), pricing_mode="per_call",
        max_input_tokens=0, max_output_tokens=0,
    )
    values.update(overrides)
    row = ModelPoolConfig(**values)
    model_pool_db.session.add(row)
    model_pool_db.session.commit()
    return row


def _patch_pricing(monkeypatch, row):
    from internal.core.billing.pricing_engine import PricingEngine

    monkeypatch.setattr(PricingEngine, "_load_model", lambda self, model_id: row)
    monkeypatch.setattr(
        PricingEngine,
        "_config",
        lambda self, code, default: {"credits_per_yuan": 100, "credits_per_1k_tokens": 1}.get(code, default),
    )


def test_ensure_provider_rows_idempotent(model_pool_db):
    inserted = svc.ensure_provider_rows()
    assert inserted == 6
    assert svc.ensure_provider_rows() == 0  # 二次幂等
    rows = (
        model_pool_db.session.query(ModelPoolConfig)
        .filter(ModelPoolConfig.model_type == "web_search")
        .all()
    )
    assert len(rows) == 6
    bocha = next(r for r in rows if r.provider == "bocha")
    assert int(bocha.priority) == 50                    # 质量 5.0 → priority 50
    assert str(bocha.price_per_call) in ("0.020000", "0.02")
    assert str(bocha.cost_per_call) in ("0.003600", "0.0036")
    assert bocha.pricing_mode == "per_call"             # 新 seed 必须显式按次，避免默认 token


def test_list_candidates_sorted_by_priority_and_skips_unknown_adapter(model_pool_db):
    svc.ensure_provider_rows()
    # 插入一个无适配器的 provider 行（未实装数据残留）→ 应被跳过
    model_pool_db.session.add(
        ModelPoolConfig(
            provider="not_implemented_x", model_name="web-search", display_name="X",
            description="", tier="0", capabilities=[], model_type="web_search",
            status="active", priority=99, price_per_call=Decimal("0.02"),
            cost_per_call=Decimal("0"), pricing_mode="per_call",
            max_input_tokens=0, max_output_tokens=0,
        )
    )
    model_pool_db.session.commit()

    candidates = svc.list_candidates()

    providers = [c["row"].provider for c in candidates]
    assert "not_implemented_x" not in providers
    assert providers[0] == "bocha"                      # 最高优先级
    assert providers == ["bocha", "tavily", "serpapi", "exa", "brave", "ddgs"]


def test_resolve_key_filters_inactive_and_quota_exhausted(model_pool_db):
    model_pool_db.session.add(ModelKeyConfig(
        provider="bocha", key_alias="disabled-key",
        key_value_encrypted=encrypt_key_value("sk-disabled"), status="disabled",
    ))
    model_pool_db.session.add(ModelKeyConfig(
        provider="bocha", key_alias="exhausted-key",
        key_value_encrypted=encrypt_key_value("sk-exhausted"), status="active",
        tenant_quota=Decimal("10"), used_credits=Decimal("10"),
    ))
    model_pool_db.session.add(ModelKeyConfig(
        provider="bocha", key_alias="live-key",
        key_value_encrypted=encrypt_key_value("sk-live"), status="active",
        tenant_quota=Decimal("10"), used_credits=Decimal("3"),
    ))
    model_pool_db.session.commit()

    key_id, plaintext = svc.resolve_key("bocha")

    assert plaintext == "sk-live"
    assert key_id


def test_resolve_key_returns_empty_when_none(model_pool_db):
    assert svc.resolve_key("bocha") == ("", "")


def test_record_key_success_increments_and_disables_at_quota(model_pool_db):
    key = ModelKeyConfig(
        provider="bocha", key_alias="k", key_value_encrypted=encrypt_key_value("sk"),
        status="active", tenant_quota=Decimal("2"), used_credits=Decimal("1"),
    )
    model_pool_db.session.add(key)
    model_pool_db.session.commit()

    svc.record_key_success(str(key.id))

    refreshed = model_pool_db.session.get(ModelKeyConfig, key.id)
    assert Decimal(str(refreshed.used_credits)) == Decimal("2")
    assert refreshed.status == "disabled"               # 达额度自动禁用


def test_charge_search_skips_without_account(model_pool_db, monkeypatch):
    """无账号不扣用户，但**成本必记**（account_id 为空、actual=0、cost>0）。"""
    row = _web_search_row(model_pool_db)
    _patch_pricing(monkeypatch, row)
    result = svc.charge_search(None, model_id=str(row.id), task_id="t", provider="bocha", query="q")
    assert result["skipped"] is True
    assert result["reason"] == "no_account"

    from internal.model.billing import BillingUsageEvent

    events = model_pool_db.session.query(BillingUsageEvent).filter_by(source_type="web_search").all()
    assert len(events) == 1
    assert events[0].account_id is None
    assert events[0].actual_credits == 0
    assert events[0].cost_credits >= 1
    assert events[0].resource_kind == "web_search"


def test_charge_search_skips_when_system_borne(model_pool_db, monkeypatch):
    """billable=False（系统承担）时不扣用户，但仍记成本。"""
    row = _web_search_row(model_pool_db)
    _patch_pricing(monkeypatch, row)
    monkeypatch.setattr(rbs, "feature_billable", lambda key: False)
    result = svc.charge_search(
        "11111111-1111-1111-1111-111111111111",
        model_id=str(row.id), task_id="t", provider="bocha", query="q",
    )
    assert result["skipped"] is True
    assert result["reason"] == "system_borne"


def test_charge_search_charges_per_call_units_and_is_idempotent(model_pool_db, monkeypatch):
    """按次计费：0.02 元/次 × credits_per_yuan(100) = 2 算力；幂等键稳定。"""
    monkeypatch.setattr(rbs, "feature_billable", lambda key: True)
    row = _web_search_row(model_pool_db)

    captured = {}

    # PricingEngine 在 charge_search 内创建（走真实 db.session）：patch 模型加载与
    # 计费配置读取指向测试数据，隔离部署库。
    from internal.core.billing.pricing_engine import PricingEngine

    monkeypatch.setattr(PricingEngine, "_load_model", lambda self, model_id: row)
    monkeypatch.setattr(
        PricingEngine,
        "_config",
        lambda self, code, default: {"credits_per_yuan": 100, "credits_per_1k_tokens": 1}.get(code, default),
    )

    def _fake_consume(self, account_id, source_id, *, compute_units, description, source):
        captured.update(
            account_id=account_id, source_id=source_id,
            compute_units=compute_units, description=description, source=source,
        )
        return {"amount": -compute_units, "insufficient": False}

    monkeypatch.setattr(CreditService, "consume_units", _fake_consume)

    result = svc.charge_search(
        "11111111-1111-1111-1111-111111111111",
        model_id=str(row.id), task_id="msg-1", provider="bocha", query="同一个查询",
    )

    assert captured["compute_units"] == 2
    assert captured["source"] == "feature"
    assert "网页搜索" in captured["description"]
    assert result["billing_basis"] == "per_call"
    assert result["quantity"] == 1
    assert result["unit"] == "call"

    # 对账事件：与模型调用同表，source_type='web_search'，quantity/unit 记计量
    from internal.model.billing import BillingUsageEvent

    events = (
        model_pool_db.session.query(BillingUsageEvent)
        .filter_by(source_type="web_search")
        .all()
    )
    assert len(events) == 1
    assert events[0].quantity == 1
    assert events[0].unit == "call"
    assert events[0].estimated_credits == 2      # 售价 0.02 元 → 2 算力
    assert events[0].cost_credits >= 1           # 成本 0.0036 元 → 1 算力（ceil）

    # 同一 idempotency 输入 → 同一 source_id（幂等键稳定）
    first_source_id = captured["source_id"]
    svc.charge_search(
        "11111111-1111-1111-1111-111111111111",
        model_id=str(row.id), task_id="msg-1", provider="bocha", query="同一个查询",
    )
    assert captured["source_id"] == first_source_id
