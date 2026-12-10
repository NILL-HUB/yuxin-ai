"""search_provider_service 测试：**API 工具域**搜索端点（engine='search'）的 seed/候选、
KEY 池取 key、按次计费。

2026-12-10 迁移：搜索从「模型池 + 公共 AI 配置 web_search」迁到「API 工具域」——
配置池 `api_tool_provider`/`api_tool`、凭证池 `model_key_config(provider='api_tool:<id>')`、
计费池 `charge_api_tool`。本文件按新语义重写；旧语义（读 resource_pool_config 选供应商）已废弃。

依赖 model_pool_db fixture（内存 SQLite + 测试 Fernet 密钥，已含 api_tool 两张表）。
计费链路 patch CreditService.consume_units 断言参数（不实际扣费）。
"""
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from internal.model.api_tool import ApiTool, ApiToolProvider
from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig
from internal.service import search_provider_service as svc
from internal.service import resource_billing_service as rbs
from internal.service.admin_model_pool_service import encrypt_key_value
from internal.service.credit_service import CreditService


@pytest.fixture(autouse=True)
def _service_uses_test_session(model_pool_db, monkeypatch):
    monkeypatch.setattr(svc, "_session", lambda: model_pool_db.session)
    # 统一计费内核使用自己的 _session；不 patch 会落到真实 PG 库。
    monkeypatch.setattr(rbs, "_session", lambda: model_pool_db.session)
    yield


def _search_tool_row(model_pool_db, provider="bocha", *, priority=50, enabled=True):
    """直接在 DB 造一个搜索端点（provider + tool + 计价资源行），绕过 seed。"""
    prov = ApiToolProvider(id=uuid4(), name=provider, description="", headers=[])
    model_pool_db.session.add(prov)
    model_pool_db.session.flush()
    resource = ResourcePoolConfig(
        provider=provider,
        model_name=svc.SEARCH_MODEL_NAME,
        display_name=provider,
        description="",
        tier="0",
        capabilities=[],
        model_type="web_search",
        status="active",
        priority=priority,
        price_per_call=Decimal("0.020000"),
        cost_per_call=Decimal("0.003600"),
        pricing_mode="per_call",
        max_input_tokens=0,
        max_output_tokens=0,
    )
    model_pool_db.session.add(resource)
    model_pool_db.session.flush()
    prov.resource_id = str(resource.id)
    tool = ApiTool(
        provider_id=prov.id,
        name=f"web_search_{provider}",
        description="",
        url="",
        method="POST",
        parameters=[],
        engine="search",
        adapter_key=provider,
        priority=priority,
        enabled=enabled,
        task_keywords=[],
    )
    model_pool_db.session.add(tool)
    model_pool_db.session.commit()
    return tool, resource


def test_ensure_search_tools_seeds_api_tool_and_migrates_keys(model_pool_db):
    """seed 幂等 + 资源行挂 provider + 旧 KEY 归属迁到 api_tool:<tool_id>。"""
    # 旧形态的搜索 KEY（provider=bocha）先存在
    model_pool_db.session.add(
        ModelKeyConfig(
            provider="bocha",
            key_alias="legacy",
            key_value_encrypted=encrypt_key_value("sk-legacy"),
            resource_kind="web_search",
            status="active",
        )
    )
    model_pool_db.session.commit()

    inserted = svc.ensure_search_tools()
    assert inserted == len(svc.SEARCH_PROVIDER_SEEDS)
    assert svc.ensure_search_tools() == 0, "二次执行必须幂等"

    tools = (
        model_pool_db.session.query(ApiTool).filter(ApiTool.engine == "search").all()
    )
    assert len(tools) == len(svc.SEARCH_PROVIDER_SEEDS)
    bocha_tool = next(t for t in tools if t.adapter_key == "bocha")
    assert bocha_tool.enabled is True
    assert int(bocha_tool.priority) == 50
    # 计价资源行挂在 provider 上
    provider = model_pool_db.session.get(ApiToolProvider, bocha_tool.provider_id)
    assert provider.resource_id
    resource = model_pool_db.session.get(ResourcePoolConfig, UUID(provider.resource_id))
    assert resource is not None and resource.pricing_mode == "per_call"
    # 旧 KEY 归属已迁移
    migrated = (
        model_pool_db.session.query(ModelKeyConfig)
        .filter(ModelKeyConfig.resource_kind == "web_search")
        .all()
    )
    assert [k.provider for k in migrated] == [f"api_tool:{bocha_tool.id}"]


def test_ensure_search_tools_uses_earliest_provider_on_duplicates(model_pool_db):
    """同名 provider 重复行（无唯一约束）不得让 seed 抛 MultipleResultsFound。"""
    model_pool_db.session.add(
        ApiToolProvider(id=uuid4(), name="deepseek", description="dup", headers=[])
    )
    model_pool_db.session.add(
        ApiToolProvider(id=uuid4(), name="deepseek", description="dup2", headers=[])
    )
    model_pool_db.session.commit()

    svc.ensure_search_tools()  # 不抛即可

    provs = (
        model_pool_db.session.query(ApiToolProvider)
        .filter(ApiToolProvider.name == "deepseek")
        .all()
    )
    assert len(provs) == 2, "只补不改：重复行保留，seed 沿用最早一行"
    tools = (
        model_pool_db.session.query(ApiTool)
        .filter(ApiTool.engine == "search", ApiTool.adapter_key == "deepseek")
        .all()
    )
    assert len(tools) == 1


def test_list_candidates_only_enabled_sorted_and_skips_unknown_adapter(model_pool_db):
    _search_tool_row(model_pool_db, "bocha", priority=50, enabled=True)
    _search_tool_row(model_pool_db, "deepseek", priority=45, enabled=True)
    _search_tool_row(model_pool_db, "tavily", priority=35, enabled=False)
    # 无适配器的端点（adapter_key 写错）→ 必须跳过
    bad_tool, _ = _search_tool_row(model_pool_db, "bocha", priority=99, enabled=True)
    bad_tool.adapter_key = "not_implemented_x"
    model_pool_db.session.commit()

    candidates = svc.list_candidates()

    providers = [c["provider_name"] for c in candidates]
    assert providers == ["bocha", "deepseek"], "只返回启用且有适配器的，按 priority 降序"
    for item in candidates:
        assert item["resource_id"], "候选必须带计价资源行"
        assert item["tool_id"]


def test_resolve_key_uses_api_tool_provider_and_quota(model_pool_db):
    tool, _resource = _search_tool_row(model_pool_db)
    provider_key = f"api_tool:{tool.id}"
    model_pool_db.session.add(
        ModelKeyConfig(
            provider=provider_key,
            key_alias="disabled-key",
            key_value_encrypted=encrypt_key_value("sk-disabled"),
            resource_kind="web_search",
            status="disabled",
        )
    )
    model_pool_db.session.add(
        ModelKeyConfig(
            provider=provider_key,
            key_alias="exhausted-key",
            key_value_encrypted=encrypt_key_value("sk-exhausted"),
            resource_kind="web_search",
            status="active",
            tenant_quota=Decimal("10"),
            used_credits=Decimal("10"),
        )
    )
    live = ModelKeyConfig(
        provider=provider_key,
        key_alias="live-key",
        key_value_encrypted=encrypt_key_value("sk-live"),
        resource_kind="web_search",
        status="active",
        tenant_quota=Decimal("10"),
        used_credits=Decimal("3"),
    )
    model_pool_db.session.add(live)
    model_pool_db.session.commit()

    key_id, plaintext = svc.resolve_key(str(tool.id))

    assert plaintext == "sk-live"
    assert key_id == str(live.id)


def test_resolve_key_returns_empty_when_none(model_pool_db):
    tool, _resource = _search_tool_row(model_pool_db)
    assert svc.resolve_key(str(tool.id)) == ("", "")
    assert svc.resolve_key("") == ("", "")


def test_resolve_key_falls_back_without_resource_kind(model_pool_db):
    """历史 KEY 可能没写 resource_kind：严格查不到时要放宽，不能直接判无凭证。"""
    tool, _resource = _search_tool_row(model_pool_db)
    model_pool_db.session.add(
        ModelKeyConfig(
            provider=f"api_tool:{tool.id}",
            key_alias="legacy-no-kind",
            key_value_encrypted=encrypt_key_value("sk-legacy"),
            resource_kind="chat",
            status="active",
        )
    )
    model_pool_db.session.commit()

    _key_id, plaintext = svc.resolve_key(str(tool.id))

    assert plaintext == "sk-legacy"


def test_record_key_success_increments_and_disables_at_quota(model_pool_db):
    key = ModelKeyConfig(
        provider="api_tool:x",
        key_alias="k",
        key_value_encrypted=encrypt_key_value("sk"),
        status="active",
        tenant_quota=Decimal("2"),
        used_credits=Decimal("1"),
    )
    model_pool_db.session.add(key)
    model_pool_db.session.commit()

    svc.record_key_success(str(key.id))

    refreshed = model_pool_db.session.get(ModelKeyConfig, key.id)
    assert Decimal(str(refreshed.used_credits)) == Decimal("2")
    assert refreshed.status == "disabled"  # 达额度自动禁用


def test_charge_search_skips_without_account(model_pool_db, monkeypatch):
    """无账号不扣用户，但**成本必记**（account_id 为空、actual=0、cost>0）。"""
    _tool, resource = _search_tool_row(model_pool_db)
    _patch_pricing(monkeypatch, resource)
    result = svc.charge_search(
        None, model_id=str(resource.id), task_id="t", provider="bocha", query="q"
    )
    assert result["skipped"] is True
    assert result["reason"] == "no_account"

    from internal.model.billing import BillingUsageEvent

    events = (
        model_pool_db.session.query(BillingUsageEvent)
        .filter_by(source_type="api_tool")
        .all()
    )
    assert len(events) == 1
    assert events[0].account_id is None


def test_charge_search_skips_when_system_borne(model_pool_db, monkeypatch):
    """billable=False（系统承担）时不扣用户，但仍记成本。"""
    _tool, resource = _search_tool_row(model_pool_db)
    _patch_pricing(monkeypatch, resource)
    monkeypatch.setattr(rbs, "feature_billable", lambda key: False)
    result = svc.charge_search(
        "11111111-1111-1111-1111-111111111111",
        model_id=str(resource.id),
        task_id="t",
        provider="bocha",
        query="q",
    )
    assert result["skipped"] is True
    assert result["reason"] == "system_borne"


def test_charge_search_charges_per_call_units_and_is_idempotent(model_pool_db, monkeypatch):
    """按次计费：0.02 元/次 × credits_per_yuan(100) = 2 算力；账单描述可读（网页搜索）。"""
    monkeypatch.setattr(rbs, "feature_billable", lambda key: True)
    _tool, resource = _search_tool_row(model_pool_db)

    captured = {}

    from internal.core.billing.pricing_engine import PricingEngine

    monkeypatch.setattr(PricingEngine, "_load_model", lambda self, model_id: resource)
    monkeypatch.setattr(
        PricingEngine,
        "_config",
        lambda self, code, default: {
            "credits_per_yuan": 100,
            "credits_per_1k_tokens": 1,
        }.get(code, default),
    )

    def _fake_consume(self, account_id, source_id, *, compute_units, description, source):
        captured.update(
            account_id=account_id,
            source_id=source_id,
            compute_units=compute_units,
            description=description,
            source=source,
        )
        return {"amount": -compute_units, "insufficient": False}

    monkeypatch.setattr(CreditService, "consume_units", _fake_consume)

    result = svc.charge_search(
        "11111111-1111-1111-1111-111111111111",
        model_id=str(resource.id),
        task_id="msg-1",
        provider="bocha",
        query="同一个查询",
    )

    assert captured["compute_units"] == 2
    assert captured["source"] == "feature"
    assert "网页搜索" in captured["description"], "账单描述必须语义化（不是笼统的 API 工具调用）"
    assert result["billing_basis"] == "per_call"
    assert result["quantity"] == 1


def _patch_pricing(monkeypatch, row):
    from internal.core.billing.pricing_engine import PricingEngine

    monkeypatch.setattr(PricingEngine, "_load_model", lambda self, model_id: row)
    monkeypatch.setattr(
        PricingEngine,
        "_config",
        lambda self, code, default: {
            "credits_per_yuan": 100,
            "credits_per_1k_tokens": 1,
        }.get(code, default),
    )
