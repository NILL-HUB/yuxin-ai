"""admin_agent 配置收敛守卫（2026-12-18）。

管理端 Agent 是平台治理能力：不再登记为公共 AI 功能配置项（管理员无需也不能
单独为它绑定模型），而是复用用户端主模型解析链，同时保持平台成本记账。
"""
from types import SimpleNamespace

import internal.service.public_ai_feature_service as public_ai_feature_service


def _feature(feature_key):
    for item in public_ai_feature_service._BUILTIN_FEATURES:
        if item["feature_key"] == feature_key:
            return item
    return None


def test_admin_agent_not_a_public_ai_feature():
    assert _feature("admin_agent") is None
    assert _feature("memory_policy_routing") is None


def test_admin_agent_model_reuses_assistant_chain_and_keeps_platform_billing_key(monkeypatch):
    from internal.service.admin_agent_chat_service import AdminAgentChatService
    from internal.service.language_model_service import LanguageModelService

    captured = {"feature_key": None}
    fake_llm = SimpleNamespace()

    def _fake_get_feature_model(cls, feature_key):
        captured["feature_key"] = feature_key
        return fake_llm

    monkeypatch.setattr(
        LanguageModelService, "get_feature_model", classmethod(_fake_get_feature_model)
    )
    service = AdminAgentChatService(db=None)
    llm = service._build_model()
    assert captured["feature_key"] == "assistant_agent"
    assert getattr(llm, "_feature_key", "") == "admin_agent"


def test_admin_agent_chat_runs_in_platform_trigger_scope(monkeypatch):
    from internal.service.admin_agent_chat_service import AdminAgentChatService
    from internal.service.model_failover_context import get_model_failover_context

    seen = {}

    def _fake_chat_impl(self, **kwargs):
        ctx = get_model_failover_context()
        seen.update(
            trigger_kind=getattr(ctx, "trigger_kind", None),
            account_id=getattr(ctx, "account_id", None),
            activity_kind=getattr(ctx, "activity_kind", None),
        )
        yield "event: end"

    monkeypatch.setattr(AdminAgentChatService, "_chat_impl", _fake_chat_impl)
    service = AdminAgentChatService(db=None)
    frames = list(
        service.chat(
            agent_id="a",
            admin_user_id="u",
            admin_permissions=[],
            query="hello",
            conversation_id="c",
            schedule_run_id="run-1",
        )
    )
    assert frames
    assert seen == {
        "trigger_kind": "platform",
        "account_id": None,
        "activity_kind": "admin_agent_run",
    }
    # 退出后 context 必须恢复，不得泄漏到调用方后续用户请求
    assert get_model_failover_context() is None
