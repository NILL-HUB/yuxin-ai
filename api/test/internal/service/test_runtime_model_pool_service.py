from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from internal.model.model_pool_entity import ModelKeyConfig, ModelPoolConfig
from internal.service.runtime_model_pool_service import RuntimeModelPoolService


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


def _make_model(db, **overrides):
    model = ModelPoolConfig(
        id=overrides.pop("id", uuid4()),
        provider=overrides.pop("provider", "openai"),
        model_name=overrides.pop("model_name", "gpt-4o"),
        display_name=overrides.pop("display_name", ""),
        model_type=overrides.pop("model_type", "chat"),
        tier=overrides.pop("tier", "standard"),
        capabilities=overrides.pop("capabilities", ["chat"]),
        price_per_1k_tokens=overrides.pop("price_per_1k_tokens", Decimal("0.03")),
        input_cost_per_1k_tokens=overrides.pop("input_cost_per_1k_tokens", Decimal("0")),
        output_cost_per_1k_tokens=overrides.pop("output_cost_per_1k_tokens", Decimal("0")),
        max_tokens=overrides.pop("max_tokens", 128000),
        max_input_tokens=overrides.pop("max_input_tokens", 128000),
        max_output_tokens=overrides.pop("max_output_tokens", 0),
        status=overrides.pop("status", "active"),
        fallback_model_id=overrides.pop("fallback_model_id", None),
        priority=overrides.pop("priority", 0),
    )
    db.session.add(model)
    db.session.commit()
    return model


def _make_key(db, **overrides):
    key = ModelKeyConfig(
        id=overrides.pop("id", uuid4()),
        provider=overrides.pop("provider", "openai"),
        key_alias=overrides.pop("key_alias", "alias"),
        key_value_encrypted=overrides.pop("key_value_encrypted", ""),
        tenant_quota=overrides.pop("tenant_quota", Decimal("100.0000")),
        status=overrides.pop("status", "active"),
        failure_count=overrides.pop("failure_count", 0),
        last_used_at=overrides.pop("last_used_at", None),
        circuit_opened_at=overrides.pop("circuit_opened_at", None),
        expires_at=overrides.pop("expires_at", None),
        used_credits=overrides.pop("used_credits", Decimal("0.0000")),
        model_id=overrides.pop("model_id", None),
    )
    db.session.add(key)
    db.session.commit()
    return key


def _service(db):
    from unittest.mock import MagicMock
    mock_manager = MagicMock()
    mock_manager.get_or_load_provider.return_value = MagicMock(default_base_url="https://api.openai.com/v1")
    return RuntimeModelPoolService(db=db, language_model_manager=mock_manager)


class TestRuntimeModelPoolService:
    def test_get_active_models_should_filter_by_tier_and_sort_by_priority(self, model_pool_db):
        _make_model(model_pool_db, provider="openai", model_name="a", priority=10)
        _make_model(model_pool_db, provider="openai", model_name="b", priority=5)
        _make_model(model_pool_db, provider="openai", model_name="c", priority=20, status="disabled")
        _make_model(model_pool_db, provider="deepseek", model_name="d", tier="strong", priority=1)

        service = _service(model_pool_db)
        models = service.get_active_models("standard")

        assert [m.model_name for m in models] == ["a", "b"]

    def test_select_model_with_fallback_should_return_primary_and_candidates(self, model_pool_db):
        primary = _make_model(model_pool_db, provider="openai", model_name="primary", priority=10)
        fallback = _make_model(model_pool_db, provider="deepseek", model_name="fallback", priority=5)

        service = _service(model_pool_db)
        head, candidates = service.select_model_with_fallback("standard")

        assert head.id == primary.id
        assert [c.id for c in candidates] == [fallback.id]

    def test_select_model_with_fallback_should_return_none_when_db_empty(self, model_pool_db):
        service = _service(model_pool_db)
        head, candidates = service.select_model_with_fallback("standard")

        assert head is None
        assert candidates == []

    def test_select_model_with_fallback_sorts_by_cost_within_tier(self, model_pool_db):
        _make_model(
            model_pool_db, provider="openai", model_name="expensive-model", priority=1,
            input_cost_per_1k_tokens=Decimal("1"), output_cost_per_1k_tokens=Decimal("2"),
        )
        _make_model(
            model_pool_db, provider="deepseek", model_name="cheap-model", priority=1,
            input_cost_per_1k_tokens=Decimal("0.5"), output_cost_per_1k_tokens=Decimal("0.5"),
        )

        service = _service(model_pool_db)
        head, candidates = service.select_model_with_fallback("standard")

        assert head.model_name == "cheap-model"
        assert [c.model_name for c in candidates] == ["expensive-model"]

    def test_select_model_with_fallback_priority_wins_over_cost(self, model_pool_db):
        _make_model(
            model_pool_db, provider="openai", model_name="cheap-low-priority", priority=1,
            input_cost_per_1k_tokens=Decimal("0.1"), output_cost_per_1k_tokens=Decimal("0.1"),
        )
        _make_model(
            model_pool_db, provider="deepseek", model_name="expensive-high-priority", priority=2,
            input_cost_per_1k_tokens=Decimal("5"), output_cost_per_1k_tokens=Decimal("5"),
        )

        service = _service(model_pool_db)
        head, candidates = service.select_model_with_fallback("standard")

        assert head.model_name == "expensive-high-priority"

    def test_get_keys_for_model_should_filter_active_unexpired_and_with_quota(self, model_pool_db):
        model = _make_model(model_pool_db, provider="openai", model_name="m", priority=10)
        past = _now() - timedelta(hours=1)
        future = _now() + timedelta(days=1)

        k_active_low = _make_key(model_pool_db, key_alias="low", provider="openai", used_credits=Decimal("0"))
        k_active_high = _make_key(model_pool_db, key_alias="high", provider="openai", used_credits=Decimal("50"))
        k_bound = _make_key(model_pool_db, key_alias="bound", provider="openai", used_credits=Decimal("10"), model_id=str(model.id))
        k_expired = _make_key(model_pool_db, key_alias="expired", provider="openai", expires_at=past)
        k_exhausted = _make_key(model_pool_db, key_alias="exhausted", provider="openai", tenant_quota=Decimal("10"), used_credits=Decimal("10"))
        k_circuit = _make_key(model_pool_db, key_alias="circuit", provider="openai", status="circuit_open", circuit_opened_at=_now())
        k_other_model = _make_key(model_pool_db, key_alias="other", provider="openai", model_id=str(uuid4()))

        service = _service(model_pool_db)
        keys = service.get_keys_for_model(model.id)

        aliases = [k.key_alias for k in keys]
        assert "low" in aliases
        assert "bound" in aliases
        assert "high" in aliases
        assert aliases == ["low", "bound", "high"]
        assert "expired" not in aliases
        assert "exhausted" not in aliases
        assert "circuit" not in aliases
        assert "other" not in aliases
        _ = (k_active_low, k_active_high, k_bound, k_expired, k_exhausted, k_circuit, k_other_model, future)

    def test_select_key_should_pick_least_used_key_for_load_balancing(self, model_pool_db):
        model = _make_model(model_pool_db, provider="openai", model_name="m", priority=10)
        _make_key(model_pool_db, key_alias="busy", provider="openai", used_credits=Decimal("80"))
        _make_key(model_pool_db, key_alias="idle", provider="openai", used_credits=Decimal("1"))

        service = _service(model_pool_db)
        key = service.select_key(model.id)

        assert key.key_alias == "idle"

    def test_record_key_success_should_update_usage_and_disable_on_quota_exhaustion(self, model_pool_db):
        model = _make_model(model_pool_db, provider="openai", model_name="m", priority=10)
        key = _make_key(model_pool_db, key_alias="k", provider="openai", tenant_quota=Decimal("100"), used_credits=Decimal("0"))

        service = _service(model_pool_db)
        service.record_key_success(key.id, credits_used=30)

        refreshed = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key.id).one()
        assert Decimal(str(refreshed.used_credits)) == Decimal("30")
        assert refreshed.last_used_at is not None
        assert refreshed.status == "active"

        service.record_key_success(key.id, credits_used=70)
        refreshed = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key.id).one()
        assert Decimal(str(refreshed.used_credits)) >= Decimal("100")
        assert refreshed.status == "disabled"
        _ = model

    def test_record_key_failure_should_increment_count_and_open_circuit_at_threshold(self, model_pool_db):
        model = _make_model(model_pool_db, provider="openai", model_name="m", priority=10)
        key = _make_key(model_pool_db, key_alias="k", provider="openai")

        service = _service(model_pool_db)
        assert service.record_key_failure(key.id) is False
        assert service.record_key_failure(key.id) is False
        assert service.record_key_failure(key.id) is True

        refreshed = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key.id).one()
        assert refreshed.failure_count == 3
        assert refreshed.status == "circuit_open"
        _ = model

    def test_record_key_failure_should_open_circuit_immediately_for_auth_errors(self, model_pool_db):
        """401/Key 失效不会自愈：首次失败即熔断，避免 select_key 永远选到坏 Key。"""
        model = _make_model(model_pool_db, provider="openai", model_name="m", priority=10)
        key = _make_key(model_pool_db, key_alias="k", provider="openai")

        service = _service(model_pool_db)
        assert service.record_key_failure(key.id, immediate=True) is True

        refreshed = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key.id).one()
        assert refreshed.failure_count == 1
        assert refreshed.status == "circuit_open"
        assert refreshed.circuit_opened_at is not None
        _ = model

    def test_record_key_failure_should_open_circuit_at_configurable_threshold(self, model_pool_db, monkeypatch):
        service = _service(model_pool_db)
        monkeypatch.setattr(
            service,
            "_key_pool_config",
            lambda: {"failure_threshold": 2, "cooldown_seconds": 300},
        )
        key = _make_key(model_pool_db, provider="openai", model_id=None)

        assert service.record_key_failure(key.id) is False
        assert service.record_key_failure(key.id) is True
        model_pool_db.session.expire_all()
        reloaded = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key.id).one()
        assert reloaded.status == "circuit_open"
        assert reloaded.circuit_opened_at is not None

    def test_get_keys_for_model_should_recover_key_after_cooldown(self, model_pool_db, monkeypatch):
        service = _service(model_pool_db)
        # cooldown_seconds 必须 > 0（C1 的 int 校验统一拒绝 <= 0），
        # 因此用「回拨 circuit_opened_at」来模拟冷却已过，而不是把冷却设为 0。
        monkeypatch.setattr(
            service,
            "_key_pool_config",
            lambda: {"failure_threshold": 1, "cooldown_seconds": 300},
        )
        model = _make_model(model_pool_db, provider="openai")
        key = _make_key(model_pool_db, provider="openai", model_id=None)
        service.record_key_failure(key.id)
        model_pool_db.session.expire_all()
        assert model_pool_db.session.query(ModelKeyConfig).filter(
            ModelKeyConfig.id == key.id
        ).one().status == "circuit_open"

        # 把熔断时间回拨到冷却期之前（600s 前 > 300s 冷却），模拟冷却已到
        stale = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key.id).one()
        stale.circuit_opened_at = service._now() - timedelta(seconds=600)
        model_pool_db.session.commit()

        keys = service.get_keys_for_model(model.id)

        assert [k.id for k in keys] == [key.id]
        model_pool_db.session.expire_all()
        recovered = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key.id).one()
        assert recovered.status == "active"
        assert recovered.failure_count == 0
        assert recovered.circuit_opened_at is None

    def test_get_keys_for_model_should_not_recover_before_cooldown(self, model_pool_db, monkeypatch):
        service = _service(model_pool_db)
        monkeypatch.setattr(
            service,
            "_key_pool_config",
            lambda: {"failure_threshold": 1, "cooldown_seconds": 3600},
        )
        model = _make_model(model_pool_db, provider="openai")
        key = _make_key(model_pool_db, provider="openai", model_id=None)
        service.record_key_failure(key.id)

        assert service.get_keys_for_model(model.id) == []

    def test_get_keys_for_model_should_not_recover_manual_circuit_without_timestamp(self, model_pool_db):
        """手动熔断（无 timestamp）不得被自动恢复——否则 admin 拉闸会被静默撤销。"""
        service = _service(model_pool_db)
        model = _make_model(model_pool_db, provider="openai")
        # 模拟 admin set_key_status 的效果：只置 circuit_open，不写 circuit_opened_at
        _make_key(
            model_pool_db,
            provider="openai",
            model_id=None,
            status="circuit_open",
            circuit_opened_at=None,
        )

        assert service.get_keys_for_model(model.id) == []

    def test_get_keys_for_model_should_not_recover_key_of_other_provider(self, model_pool_db, monkeypatch):
        """冷却恢复只作用于本 provider，不得跨界复活其它供应商的 Key。

        判别力关键：other 的熔断时间必须**回拨到冷却期之外**（7200s > 3600s），
        这样「未收窄 provider」的旧实现会复活它（测试失败），收窄后才会通过。
        若写成 `circuit_opened_at=_now()`，旧实现也会因「冷却未到」而跳过，测试恒真。
        """
        service = _service(model_pool_db)
        monkeypatch.setattr(
            service,
            "_key_pool_config",
            lambda: {"failure_threshold": 1, "cooldown_seconds": 3600},
        )
        model = _make_model(model_pool_db, provider="openai")
        other = _make_key(
            model_pool_db,
            provider="deepseek",
            model_id=None,
            status="circuit_open",
            circuit_opened_at=_now() - timedelta(seconds=7200),
        )

        service.get_keys_for_model(model.id)

        model_pool_db.session.expire_all()
        still_open = model_pool_db.session.query(ModelKeyConfig).filter(ModelKeyConfig.id == other.id).one()
        assert still_open.status == "circuit_open"

    # ---------------- 输出长度上限注入（max_output_tokens → max_tokens 参数） ----------------

    def test_build_llm_config_should_inject_output_max_tokens(self, model_pool_db):
        model = _make_model(
            model_pool_db, provider="openai", model_name="m", priority=10,
            max_tokens=131072, max_input_tokens=131072, max_output_tokens=4096,
        )
        key = _make_key(model_pool_db, key_alias="k", provider="openai")

        service = _service(model_pool_db)
        config = service.build_llm_config(model, key)

        assert config["parameters"] == {"max_tokens": 4096}

    def test_build_llm_config_should_not_inject_when_output_zero(self, model_pool_db):
        model = _make_model(model_pool_db, provider="openai", model_name="m", priority=10)
        key = _make_key(model_pool_db, key_alias="k", provider="openai")

        service = _service(model_pool_db)
        config = service.build_llm_config(model, key)

        assert config["parameters"] == {}

    def test_build_llm_config_should_not_inject_for_context_less_model(self, model_pool_db):
        model = _make_model(
            model_pool_db, provider="openai", model_name="m", priority=10,
            model_type="tts", max_tokens=0, max_input_tokens=0, max_output_tokens=0,
        )
        key = _make_key(model_pool_db, key_alias="k", provider="openai")

        service = _service(model_pool_db)
        config = service.build_llm_config(model, key)

        assert config["parameters"] == {}


class TestSelectModelByCapabilities:
    """按能力挑模型（2026-10-19 新增：指挥官给子任务派「擅长该事的模型」）。

    标签全部来自 admin `/admin/models` 的能力标签，代码不做模型白名单——
    因此这里只验证「匹配与排序规则」，不验证具体模型名。
    """

    def _svc(self, db):
        return _service(db)

    def test_picks_model_with_matching_capability(self, model_pool_db):
        db = model_pool_db
        _make_model(db, provider="p1", model_name="plain", capabilities=["chat"])
        coder = _make_model(db, provider="p2", model_name="coder", capabilities=["编程能力超强", "Tools"])
        best, rest, reason = self._svc(db).select_model_by_capabilities(["编程"])
        assert best is not None and best.model_name == "coder"
        assert coder in [best, *rest]
        assert "编程" in reason or "命中" in reason

    def test_english_substring_matches_free_form_tags(self, model_pool_db):
        db = model_pool_db
        _make_model(db, provider="p1", model_name="plain", capabilities=["chat"])
        _make_model(db, provider="p2", model_name="vibe", capabilities=["Vibe Coding", "1M"])
        best, _, _ = self._svc(db).select_model_by_capabilities(["coding"])
        assert best is not None and best.model_name == "vibe"

    def test_more_hits_win_over_priority(self, model_pool_db):
        db = model_pool_db
        _make_model(db, provider="p1", model_name="one_hit", capabilities=["编程"], priority=100)
        _make_model(db, provider="p2", model_name="two_hits", capabilities=["编程", "推理模型"], priority=1)
        best, _, _ = self._svc(db).select_model_by_capabilities(["编程", "推理"])
        assert best is not None and best.model_name == "two_hits", "命中更多能力的模型应胜出"

    def test_returns_none_when_nothing_matches(self, model_pool_db):
        db = model_pool_db
        _make_model(db, provider="p1", model_name="plain", capabilities=["chat"])
        best, rest, reason = self._svc(db).select_model_by_capabilities(["视频生成"])
        assert best is None and rest == []
        assert "无模型具备所需能力" in reason, "不许静默降级成随便给一个模型"

    def test_empty_requirement_is_explicit(self, model_pool_db):
        best, rest, reason = self._svc(model_pool_db).select_model_by_capabilities([])
        assert best is None and rest == [] and "为空" in reason

    def test_ignores_inactive_models(self, model_pool_db):
        db = model_pool_db
        _make_model(db, provider="p1", model_name="disabled_coder", capabilities=["编程"], status="disabled")
        best, _, _ = self._svc(db).select_model_by_capabilities(["编程"])
        assert best is None

    def test_tier_filter_applies(self, model_pool_db):
        db = model_pool_db
        _make_model(db, provider="p1", model_name="t1_coder", capabilities=["编程"], tier="1")
        _make_model(db, provider="p2", model_name="t2_coder", capabilities=["编程"], tier="2")
        best, _, _ = self._svc(db).select_model_by_capabilities(["编程"], tier="2")
        assert best is not None and best.model_name == "t2_coder"


class TestResolveDispatchTier:
    """档位解析必须校验「目标档位有 active 模型」，缺失时显式降级而不是静默。"""

    def test_returns_requested_tier_when_it_has_models(self, model_pool_db):
        _make_model(model_pool_db, provider="p1", model_name="std", tier="2")
        resolution = _service(model_pool_db).resolve_dispatch_tier("2", "chat")

        assert resolution.requested_tier == "2"
        assert resolution.effective_tier == "2"
        assert resolution.degraded is False
        assert resolution.reason == ""

    def test_missing_tier_degrades_to_nearest_cheaper_tier(self, model_pool_db):
        _make_model(model_pool_db, provider="p1", model_name="t1", tier="1")
        _make_model(model_pool_db, provider="p2", model_name="t3", tier="3")
        resolution = _service(model_pool_db).resolve_dispatch_tier("2", "chat")

        assert resolution.requested_tier == "2"
        assert resolution.effective_tier == "1", "距离相同时优先更便宜的档位"
        assert resolution.degraded is True
        assert "tier=1" in resolution.reason

    def test_returns_empty_effective_when_pool_has_no_model(self, model_pool_db):
        resolution = _service(model_pool_db).resolve_dispatch_tier("2", "chat")

        assert resolution.effective_tier == ""
        assert resolution.degraded is True
        assert "无任何 active" in resolution.reason

    def test_legacy_alias_is_canonicalized(self, model_pool_db):
        _make_model(model_pool_db, provider="p1", model_name="t1", tier="1")
        resolution = _service(model_pool_db).resolve_dispatch_tier("cheap", "chat")

        assert resolution.requested_tier == "1"
        assert resolution.effective_tier == "1"
        assert resolution.degraded is False

    def test_inactive_models_do_not_count_as_available(self, model_pool_db):
        _make_model(model_pool_db, provider="p1", model_name="t2", tier="2", status="disabled")
        _make_model(model_pool_db, provider="p2", model_name="t1", tier="1")
        resolution = _service(model_pool_db).resolve_dispatch_tier("2", "chat")

        assert resolution.effective_tier == "1"
        assert resolution.degraded is True

    def test_model_type_filter_is_respected(self, model_pool_db):
        _make_model(model_pool_db, provider="p1", model_name="embed", tier="2", model_type="embedding")
        resolution = _service(model_pool_db).resolve_dispatch_tier("2", "chat")

        assert resolution.effective_tier == "", "embedding 模型不能当作 chat 档位可用"

