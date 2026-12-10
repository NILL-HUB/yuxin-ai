import json
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from internal.exception import FailException
from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig
from internal.model.model_provider_entity import ModelProviderConfig
from internal.service.admin_model_pool_service import AdminModelPoolService, decrypt_key_value


def _seed_provider(db, name="openai"):
    """插入一条 active 供应商记录，供依赖 provider 校验的用例使用。"""
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    _ensure_provider_schema(db)
    provider = ModelProviderConfig(
        id=uuid4(),
        name=name,
        label=name,
        default_base_url="https://api.openai.com/v1",
        status="active",
        updated_at=now,
        created_at=now,
    )
    db.session.add(provider)
    db.session.commit()
    return provider


def _ensure_provider_schema(db):
    columns = {row[1] for row in db.session.execute(text("PRAGMA table_info(model_provider_config)"))}
    if "is_full_url" not in columns:
        db.session.execute(text("ALTER TABLE model_provider_config ADD COLUMN is_full_url BOOLEAN NOT NULL DEFAULT 0"))
        db.session.commit()


_NEW_PRICING_COLUMNS = [
    ("pricing_mode", "VARCHAR(16) NOT NULL DEFAULT 'token'"),
    ("peak_price_per_call", "NUMERIC NOT NULL DEFAULT 0"),
    ("peak_cost_per_call", "NUMERIC NOT NULL DEFAULT 0"),
    ("valley_price_per_call", "NUMERIC NOT NULL DEFAULT 0"),
    ("valley_cost_per_call", "NUMERIC NOT NULL DEFAULT 0"),
    ("peak_valley_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
    ("cache_pricing_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
    ("peak_windows", "TEXT NOT NULL DEFAULT '[]'"),
    ("input_cached_price_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("input_cached_cost_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("peak_input_price_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("peak_output_price_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("peak_input_cached_price_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("peak_input_cost_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("peak_output_cost_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("peak_input_cached_cost_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("valley_input_price_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("valley_output_price_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("valley_input_cached_price_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("valley_input_cost_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("valley_output_cost_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
    ("valley_input_cached_cost_per_1k_tokens", "NUMERIC NOT NULL DEFAULT 0"),
]


def _ensure_new_pricing_columns(db):
    """为 resource_pool_config 补齐峰谷/缓存定价新列（conftest DDL 尚未包含）。"""
    existing = {row[1] for row in db.session.execute(text("PRAGMA table_info(resource_pool_config)"))}
    for name, ddl in _NEW_PRICING_COLUMNS:
        if name not in existing:
            db.session.execute(text(f"ALTER TABLE resource_pool_config ADD COLUMN {name} {ddl}"))
    db.session.commit()


class TestAdminModelPoolKeyEncryption:
    def test_create_key_should_encrypt_with_fernet_and_mask_in_list(self, model_pool_db):
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        created = service.create_key({
            "provider": "openai",
            "key_alias": "fernet-key",
            "key_value": "sk-real-secret-1234567890",
            "tenant_quota": "1000",
        })

        raw = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == UUID(created["id"])).one()
        assert raw.key_value_encrypted != "sk-real-secret-1234567890"
        assert decrypt_key_value(raw.key_value_encrypted) == "sk-real-secret-1234567890"
        assert created["key_mask"] == "******"
        assert created["key_mask"] != "sk-real-secret-1234567890"

    def test_list_keys_should_return_masked_keys_without_raw_secret(self, model_pool_db):
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        service.create_key({
            "provider": "openai",
            "key_alias": "k1",
            "key_value": "sk-real-secret-1234567890",
            "tenant_quota": "1000",
        })

        result = service.list_keys(provider="openai", status="active", current_page=1, page_size=20)

        serialized = result["list"][0]
        assert serialized["key_alias"] == "k1"
        assert "key_value" not in serialized
        assert serialized["key_mask"] == "******"
        assert len(serialized["key_mask"]) == 6

    def test_update_key_should_re_encrypt_new_value(self, model_pool_db):
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        created = service.create_key({
            "provider": "openai",
            "key_alias": "k",
            "key_value": "sk-old-1234567890",
            "tenant_quota": "10",
        })

        service.update_key(UUID(created["id"]), {"key_value": "sk-new-1234567890abcdef"})

        raw = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == UUID(created["id"])).one()
        assert decrypt_key_value(raw.key_value_encrypted) == "sk-new-1234567890abcdef"
        assert raw.key_value_encrypted != "sk-old-1234567890"
        assert Decimal(str(raw.tenant_quota)) == Decimal("10.0000")


class TestAdminModelPoolPeakValleyPricing:
    def test_create_model_roundtrips_peak_valley_fields(self, model_pool_db):
        from werkzeug.datastructures import ImmutableMultiDict

        from internal.schema.admin_model_pool_schema import CreateAdminModelReq

        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        req = CreateAdminModelReq(formdata=ImmutableMultiDict([
            ("provider", "openai"),
            ("model_name", "pv-model"),
            ("peak_valley_enabled", "true"),
            ("cache_pricing_enabled", "true"),
            ("peak_windows", '[{"days":"0-6","start":"09:00","end":"18:00"}]'),
            ("peak_input_price_per_1k_tokens", "2.000000"),
            ("valley_input_price_per_1k_tokens", "1.000000"),
            ("input_cached_price_per_1k_tokens", "0.500000"),
        ]), meta={"csrf": False})
        assert req.peak_valley_enabled.data == "true"
        assert req.validate()

        req_bad = CreateAdminModelReq(formdata=ImmutableMultiDict([
            ("provider", "openai"),
            ("model_name", "pv-bad"),
            ("peak_valley_enabled", "maybe"),
        ]), meta={"csrf": False})
        assert not req_bad.validate()
        assert "peak_valley_enabled" in req_bad.errors

        created = service.create_model(req.data)
        assert created["id"]
        assert created["peak_valley_enabled"] is True
        assert created["cache_pricing_enabled"] is True
        assert json.loads(created["peak_windows"]) == [
            {"days": "0-6", "start": "09:00", "end": "18:00"}
        ]
        assert created["peak_input_price_per_1k_tokens"] == "2.000000"
        assert created["valley_input_price_per_1k_tokens"] == "1.000000"
        assert created["input_cached_price_per_1k_tokens"] == "0.500000"

        updated = service.update_model(UUID(created["id"]), {
            "peak_valley_enabled": "0",
            "valley_output_price_per_1k_tokens": "3.000000",
        })
        assert updated["peak_valley_enabled"] is False
        assert updated["valley_output_price_per_1k_tokens"] == "3.000000"
        assert json.loads(updated["peak_windows"]) == [
            {"days": "0-6", "start": "09:00", "end": "18:00"}
        ]

    def test_create_model_rejects_invalid_peak_windows_without_commit(self, model_pool_db):
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        with pytest.raises(FailException) as exc:
            service.create_model({
                "provider": "openai",
                "model_name": "pv-overlap",
                "peak_valley_enabled": "true",
                "peak_windows": json.dumps([
                    {"days": "1-5", "start": "09:00", "end": "12:00"},
                    {"days": "1,3,5", "start": "10:00", "end": "14:00"},
                ]),
            })
        assert "时段重叠" in str(exc.value)
        count = model_pool_db.session.query(ResourcePoolConfig).filter(
            ResourcePoolConfig.model_name == "pv-overlap"
        ).count()
        assert count == 0

    def test_create_model_rejects_invalid_time_format_peak_window(self, model_pool_db):
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        with pytest.raises(FailException) as exc:
            service.create_model({
                "provider": "openai",
                "model_name": "pv-badtime",
                "peak_valley_enabled": "true",
                "peak_windows": json.dumps([
                    {"days": "0-6", "start": "9:00", "end": "18:00"},
                ]),
            })
        assert "start 时间格式非法" in str(exc.value)
        count = model_pool_db.session.query(ResourcePoolConfig).filter(
            ResourcePoolConfig.model_name == "pv-badtime"
        ).count()
        assert count == 0

    def test_create_model_with_valid_peak_windows_when_disabled_or_enabled(self, model_pool_db):
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        created = service.create_model({
            "provider": "openai",
            "model_name": "pv-valid",
            "peak_valley_enabled": "true",
            "peak_windows": json.dumps([
                {"days": "1-5", "start": "08:00", "end": "24:00"},
                {"days": "6,0", "start": "10:00", "end": "22:00"},
            ]),
        })
        assert json.loads(created["peak_windows"]) == [
            {"days": "1-5", "start": "08:00", "end": "24:00"},
            {"days": "6,0", "start": "10:00", "end": "22:00"},
        ]

    def test_update_model_rejects_invalid_peak_windows_without_commit(self, model_pool_db):
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        created = service.create_model({
            "provider": "openai",
            "model_name": "pv-upd",
            "peak_valley_enabled": "true",
            "peak_windows": json.dumps([
                {"days": "1-5", "start": "09:00", "end": "18:00"},
            ]),
        })
        model_id = UUID(created["id"])
        with pytest.raises(FailException) as exc:
            service.update_model(model_id, {
                "peak_valley_enabled": "true",
                "peak_windows": json.dumps([
                    {"days": "0-6", "start": "00:00", "end": "00:00"},
                ]),
            })
        assert "恒空" in str(exc.value)
        model_pool_db.session.rollback()
        raw = model_pool_db.session.query(ResourcePoolConfig).filter(
            ResourcePoolConfig.id == model_id
        ).one()
        assert raw.peak_windows == [
            {"days": "1-5", "start": "09:00", "end": "18:00"}
        ]

    def test_update_model_valid_windows_even_when_same_overlap_disabled(self, model_pool_db):
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        created = service.create_model({
            "provider": "openai",
            "model_name": "pv-upd2",
            "peak_valley_enabled": "false",
            "peak_windows": json.dumps([
                {"days": "1-5", "start": "09:00", "end": "18:00"},
            ]),
        })
        model_id = UUID(created["id"])
        updated = service.update_model(model_id, {
            "peak_valley_enabled": "false",
            "peak_windows": json.dumps([
                {"days": "1-5", "start": "09:00", "end": "12:00"},
                {"days": "1-5", "start": "10:00", "end": "14:00"},
            ]),
        })
        assert updated["peak_valley_enabled"] is False
        assert len(json.loads(updated["peak_windows"])) == 2

class TestAdminModelPoolPerCallPricing:
    def test_create_per_call_roundtrips_flat_price(self, model_pool_db):
        """显式传 pricing_mode=per_call 时按次计价字段完整往返。"""
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)

        created = service.create_model({
            "provider": "openai",
            "model_name": "call-flat",
            "pricing_mode": "per_call",
            "price_per_call": "0.200000",
            "cost_per_call": "0.100000",
            "input_price_per_1k_tokens": "9.000000",
        })

        assert created["pricing_mode"] == "per_call"
        assert created["price_per_call"] == "0.200000"
        assert created["cost_per_call"] == "0.100000"
        raw = model_pool_db.session.query(ResourcePoolConfig).filter(
            ResourcePoolConfig.id == UUID(created["id"])
        ).one()
        assert raw.pricing_mode == "per_call"

    def test_update_per_call_peak_valley_roundtrips(self, model_pool_db):
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        created = service.create_model({
            "provider": "openai",
            "model_name": "call-pv",
            "pricing_mode": "per_call",
            "price_per_call": "0.200000",
            "cost_per_call": "0.100000",
        })

        updated = service.update_model(UUID(created["id"]), {
            "pricing_mode": "per_call",
            "peak_valley_enabled": "true",
            "peak_windows": json.dumps([
                {"days": "0-6", "start": "09:00", "end": "18:00"},
            ]),
            "peak_price_per_call": "0.300000",
            "peak_cost_per_call": "0.100000",
            "valley_price_per_call": "0.150000",
            "valley_cost_per_call": "0.100000",
        })

        assert updated["pricing_mode"] == "per_call"
        assert updated["peak_price_per_call"] == "0.300000"
        assert updated["peak_cost_per_call"] == "0.100000"
        assert updated["valley_price_per_call"] == "0.150000"
        assert updated["valley_cost_per_call"] == "0.100000"
        assert json.loads(updated["peak_windows"]) == [
            {"days": "0-6", "start": "09:00", "end": "18:00"},
        ]

    def test_rejects_per_call_price_below_cost_or_missing_price(self, model_pool_db):
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)

        with pytest.raises(FailException) as exc:
            service.create_model({
                "provider": "openai",
                "model_name": "call-loss",
                "pricing_mode": "per_call",
                "price_per_call": "0.100000",
                "cost_per_call": "0.200000",
            })
        assert "低于成本" in str(exc.value)

        with pytest.raises(FailException) as exc:
            service.create_model({
                "provider": "openai",
                "model_name": "call-empty",
                "pricing_mode": "per_call",
            })
        assert "至少需要配置一个售价" in str(exc.value)

        assert model_pool_db.session.query(ResourcePoolConfig).filter(
            ResourcePoolConfig.model_name.in_(["call-loss", "call-empty"])
        ).count() == 0


class TestWriteContractValidation:
    """写入接口缺参必须返回字段级 400，而不是 KeyError→500。"""

    def test_create_model_missing_payload_reports_both_fields(self, model_pool_db):
        from internal.exception import ValidateErrorException

        service = AdminModelPoolService(session=model_pool_db.session)

        with pytest.raises(ValidateErrorException) as exc:
            service.create_model({})

        assert set(exc.value.data) == {"provider", "model_name"}
        assert model_pool_db.session.query(ResourcePoolConfig).count() == 0

    def test_create_model_blank_string_is_rejected(self, model_pool_db):
        from internal.exception import ValidateErrorException

        service = AdminModelPoolService(session=model_pool_db.session)

        with pytest.raises(ValidateErrorException) as exc:
            service.create_model({"provider": "   ", "model_name": ""})

        assert set(exc.value.data) == {"provider", "model_name"}

    def test_create_key_missing_payload_reports_all_required_fields(self, model_pool_db):
        from internal.exception import ValidateErrorException

        service = AdminModelPoolService(session=model_pool_db.session)

        with pytest.raises(ValidateErrorException) as exc:
            service.create_key({})

        assert set(exc.value.data) == {"provider", "key_alias", "key_value"}

    def test_create_api_tool_key_does_not_require_key_value(self, model_pool_db):
        """API 工具凭证走多字段 credentials，不应被模型 Key 的 key_value 必填拦截。

        历史缺陷（2026-11-30 核查）：`create_key` 把 key_value 放进第一档必填，
        在 `api_tool:` 分支之前就抛 400，导致管理端「新建 API 工具凭证」永远失败。
        本用例断言：缺 key_value 时**不再报缺字段**，而是进到资源查找逻辑
        （本测试未建资源行，因此预期 NotFoundException 而非 ValidateErrorException）。
        """
        from internal.exception import NotFoundException

        service = AdminModelPoolService(session=model_pool_db.session)

        with pytest.raises(NotFoundException):
            service.create_key({
                "provider": "api_tool:some-provider-id",
                "key_alias": "demo",
                "credentials": [{"name": "Authorization", "value": "Bearer x"}],
            })

    def test_create_model_key_still_requires_key_value(self, model_pool_db):
        """模型 Key 仍必须提供 key_value（不能因上面的放宽而漏校验）。"""
        from internal.exception import ValidateErrorException

        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)

        with pytest.raises(ValidateErrorException) as exc:
            service.create_key({"provider": "openai", "key_alias": "no-value"})

        assert "key_value" in set(exc.value.data)

    def test_serialized_boolean_flags_are_bool_not_string(self, model_pool_db):
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        created = service.create_model({
            "provider": "openai",
            "model_name": "bool-flags",
            "peak_valley_enabled": True,
            "cache_pricing_enabled": False,
        })

        assert created["peak_valley_enabled"] is True
        assert created["cache_pricing_enabled"] is False

    def test_serialized_priority_and_fallback_survive_update(self, model_pool_db):
        _ensure_new_pricing_columns(model_pool_db)
        _seed_provider(model_pool_db)
        service = AdminModelPoolService(session=model_pool_db.session)
        created = service.create_model({
            "provider": "openai",
            "model_name": "with-priority",
            "priority": 9,
            "fallback_model_id": "fallback-target-1",
        })
        assert created["priority"] == 9
        assert created["fallback_model_id"] == "fallback-target-1"

        # 模拟前端只改显示名：未提交的 priority/fallback_model_id 必须保留
        updated = service.update_model(UUID(created["id"]), {"display_name": "renamed"})
        assert updated["priority"] == 9
        assert updated["fallback_model_id"] == "fallback-target-1"
