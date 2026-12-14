from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.http import module
from internal.exception import FailException
import internal.service.language_model_service as language_model_service


@contextmanager
def _no_app_context():
    yield


def test_get_feature_model_should_raise_when_feature_disabled(monkeypatch):
    feature_service = SimpleNamespace(is_feature_enabled=lambda feature_key: False)
    monkeypatch.setattr(language_model_service, "_ensure_app_context", _no_app_context)
    monkeypatch.setattr(
        module,
        "injector",
        SimpleNamespace(get=lambda _cls: feature_service),
    )

    with pytest.raises(FailException):
        language_model_service.LanguageModelService.get_feature_model("conductor")


class _FeatureQueryStub:
    def __init__(self, config):
        self._config = config

    def filter_by(self, **_kwargs):
        return self

    def first(self):
        return self._config


class _FeatureDbStub:
    def __init__(self, config):
        self.session = SimpleNamespace(query=lambda _cls: _FeatureQueryStub(config))


def _feature_service(config):
    from internal.service.public_ai_feature_service import PublicAIFeatureService

    return PublicAIFeatureService(db=_FeatureDbStub(config))


def test_get_feature_fallback_tier_returns_numeric_default_when_missing():
    from internal.service.public_ai_feature_service import DEFAULT_FALLBACK_TIER

    svc = _feature_service(None)
    assert svc.get_feature_fallback_tier("conductor") == DEFAULT_FALLBACK_TIER == "2"


def test_get_feature_fallback_tier_normalizes_legacy_string_alias():
    # 历史遗留的字符串档位应归一化为数字档位，避免与模型池数字档位体系断层
    svc = _feature_service(SimpleNamespace(fallback_tier="cheap"))
    assert svc.get_feature_fallback_tier("memory_consolidation") == "1"


def test_get_feature_fallback_tier_passes_through_numeric_value():
    svc = _feature_service(SimpleNamespace(fallback_tier="3"))
    assert svc.get_feature_fallback_tier("conductor") == "3"


def test_get_feature_fallback_tier_falls_back_on_unknown_value():
    """未知档位不得原样透传（会让档位解析落空），必须显式回落默认档。"""
    svc = _feature_service(SimpleNamespace(fallback_tier="ultra"))
    assert svc.get_feature_fallback_tier("conductor") == "2"


def test_builtin_features_use_numeric_tiers_only():
    """内置默认档位必须全部是模型池数字档位（禁止再写 cheap/standard/strong）。"""
    from internal.service.public_ai_feature_service import _BUILTIN_FEATURES

    tiers = {f["fallback_tier"] for f in _BUILTIN_FEATURES}
    assert tiers <= {"0", "1", "2", "3", "4", "5"}, tiers


def test_tool_billing_switches_are_not_in_public_ai_catalog():
    """工具计费开关只被 feature_billable 读取，不得进入公共 AI 模型绑定目录。"""
    from internal.service.public_ai_feature_service import (
        ALL_FEATURE_SEEDS,
        _BUILTIN_FEATURES,
    )

    tool_keys = {"builtin_tool", "mcp_tool", "skill_run", "api_tool"}
    ai_keys = {f["feature_key"] for f in _BUILTIN_FEATURES}
    assert not (tool_keys & ai_keys), f"工具计费开关泄漏进 AI 目录: {tool_keys & ai_keys}"
    seeded = {f["feature_key"] for f in ALL_FEATURE_SEEDS}
    assert tool_keys <= seeded, f"工具计费开关缺少启动补齐: {tool_keys - seeded}"


def _binding_service(config, model):
    from internal.service.public_ai_feature_service import PublicAIFeatureService

    class _Query:
        def __init__(self, result):
            self._result = result

        def filter_by(self, **_kwargs):
            return self

        def first(self):
            return self._result

    class _Db:
        def __init__(self):
            self.session = SimpleNamespace(
                query=lambda cls: _Query(config if cls.__name__ == "PublicAIFeatureConfig" else model)
            )

    return PublicAIFeatureService(db=_Db())


def test_tool_billing_switch_never_returns_model():
    """工具计费开关即使历史上有 model_config_id，也不得被当成 AI 模型返回。"""
    config = SimpleNamespace(
        enabled=True, model_config_id="m-dead", feature_category="tool"
    )
    svc = _binding_service(config, SimpleNamespace(status="active"))
    assert svc.is_tool_billing_switch("api_tool") is True
    assert svc.get_feature_model_config("api_tool") is None


def test_disabled_binding_is_not_returned_and_is_logged(caplog):
    """绑定 disabled 模型时不得静默：返回 None 并留下可检索的降级告警。"""
    import logging

    config = SimpleNamespace(enabled=True, model_config_id="m-disabled")
    model = SimpleNamespace(status="disabled")
    svc = _binding_service(config, model)

    with caplog.at_level(logging.WARNING):
        assert svc.get_feature_model_config("conductor") is None

    assert "绑定模型已失效" in caplog.text
    assert "conductor" in caplog.text


def test_behavior_switch_features_not_in_builtin_features():
    """行为开关类 feature（runtime_fallback / media_fetch / agent_checkpoint_by_conversation）
    已迁移至「全局控制配置」板块（global_control_config 表），不得再被 seed。"""
    from internal.service.public_ai_feature_service import _BUILTIN_FEATURES

    keys = {f["feature_key"] for f in _BUILTIN_FEATURES}
    assert "media_fetch" not in keys
    assert "runtime_fallback" not in keys
    assert "agent_checkpoint_by_conversation" not in keys
    # 模型绑定类 feature 保留
    assert {"conductor", "schedule_intent_parser", "admin_agent", "vision_analyze"} <= keys


class TestRoutingFeaturesRegistered:
    """路由决策 feature 必须登记在 _BUILTIN_FEATURES，否则静默降级且 admin 不可见。

    背景（回归防护）：迁移 m8b9c0d1e2f3 曾以「指挥官已完全替代 orchestrator」为由
    删除 task_classification / pool_intent_resolution / tool_selection，但 home_service
    （首页）与统一入口 OrchestratorService.build_tool_subset 仍在调用它们。记录缺失时
    is_feature_enabled 返回 True、tier 回落默认档，功能会静默降级且管理员在
    /admin/public-ai-features 看不到、绑不了模型——违反「AI 配置走 admin」强制规则。
    """

    def test_legacy_orchestrator_routing_features_registered(self):
        from internal.service.public_ai_feature_service import _BUILTIN_FEATURES

        keys = {f["feature_key"] for f in _BUILTIN_FEATURES}
        # 注意：`task_classification` 已于 2026-11-30 随 TaskClassifierService 下线
        # （迁移 a1b2c3d4e5f8，全仓零调用点），不再要求注册——继续断言它会让
        # 「已删功能」在测试里阴魂不散。
        assert {
            "pool_intent_resolution",
            "tool_selection",
            "public_agent_router",
        } <= keys

    def test_routing_features_default_tier_is_numeric(self):
        """档位必须是模型池数字档位口径（1~5），避免回落字符串档导致解析落空。"""
        from internal.service.public_ai_feature_service import _BUILTIN_FEATURES

        for feat in _BUILTIN_FEATURES:
            if feat["feature_key"] in {
                "task_classification",
                "pool_intent_resolution",
                "tool_selection",
                "public_agent_router",
            }:
                assert feat["fallback_tier"] in {"1", "2", "3", "4", "5"}
                assert feat["billable"] is False  # 平台路由决策，系统承担成本

    def test_every_registered_feature_has_required_keys(self):
        """每条登记项必须含 ensure_builtin_features 读取的全部字段。"""
        from internal.service.public_ai_feature_service import _BUILTIN_FEATURES

        required = {
            "feature_key",
            "feature_name",
            "feature_category",
            "feature_description",
            "model_type",
            "fallback_tier",
            "billable",
        }
        for feat in _BUILTIN_FEATURES:
            missing = required - set(feat)
            assert not missing, f"{feat.get('feature_key')} 缺少字段: {missing}"


def test_is_feature_enabled_reflects_record_flag():
    """is_feature_enabled 以表记录 enabled 为唯一事实源（无记录视为启用 fallback）。"""
    svc = _feature_service(SimpleNamespace(enabled=False))
    assert svc.is_feature_enabled("conductor") is False
    svc = _feature_service(SimpleNamespace(enabled=True))
    assert svc.is_feature_enabled("conductor") is True
    svc = _feature_service(None)
    assert svc.is_feature_enabled("conductor") is True


def test_system_automatic_features_are_not_billable():
    """系统自动行为不得向用户计费（2026-12-12 实测缺陷的回归守卫）。

    这些功能用户没发起、界面上也看不到扣费：
    - 会话自动命名 / 关段摘要（conversation_summary）
    - 检索内部 LLM 重排（rerank_fallback）
    - 自动打标（tag_assignment）
    - 首页助手开场白（assistant_agent_intro）

    历史现象：新账号充 200000，发一条「记午饭 30 元」→ 余额 199998（主模型 1 + 命名 1），
    但会话累计只显示 1（命名扣费挂合成 ID，JOIN 不到 message）→ 用户判定「乱计费」。
    自动行为改为系统承担后，余额与显示一致。
    """
    from internal.service.public_ai_feature_service import _BUILTIN_FEATURES

    by_key = {f["feature_key"]: f for f in _BUILTIN_FEATURES}
    for key in (
        "conversation_summary",
        "rerank_fallback",
        "tag_assignment",
        "assistant_agent_intro",
    ):
        assert by_key[key]["billable"] is False, (
            f"{key} 属系统自动行为，不得向用户计费（否则余额与界面显示对不上）"
        )

    # 用户发起的对话主路径仍计费（经 aggregator 归属 message，界面可见）
    assert by_key["direct_answer"]["billable"] is True
