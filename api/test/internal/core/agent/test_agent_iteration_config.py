from uuid import uuid4

from internal.core.agent.entities.agent_entity import (
    DEFAULT_AGENT_MAX_ITERATIONS,
    AgentConfig,
    resolve_agent_max_iterations,
)
from internal.service.global_control_config_service import (
    DEFAULT_CONFIGS,
    GlobalControlConfigService,
)


def test_agent_default_max_iterations_is_not_ten():
    """历史默认 10 步会让多步任务中途停止；默认值必须显著更高。"""
    assert DEFAULT_AGENT_MAX_ITERATIONS >= 60
    assert AgentConfig(user_id=uuid4()).max_iteration_count >= 60
    assert DEFAULT_CONFIGS["runtime_limits"]["agent_max_iterations"] >= 60


def test_runtime_limit_overrides_default_and_clamps_to_admin_limit(monkeypatch):
    def _value(key):
        return {
            "agent_max_iterations": 120,
            "agent_max_iterations_limit": 500,
        }.get(key)

    monkeypatch.setattr(
        GlobalControlConfigService,
        "get_runtime_limit",
        classmethod(lambda cls, key: _value(key)),
    )
    assert resolve_agent_max_iterations() == 120

    def _capped(key):
        return {
            "agent_max_iterations": 9999,
            "agent_max_iterations_limit": 500,
        }.get(key)

    monkeypatch.setattr(
        GlobalControlConfigService,
        "get_runtime_limit",
        classmethod(lambda cls, key: _capped(key)),
    )
    assert resolve_agent_max_iterations() == 500

    def _raised_limit(key):
        return {
            "agent_max_iterations": 800,
            "agent_max_iterations_limit": 1000,
        }.get(key)

    monkeypatch.setattr(
        GlobalControlConfigService,
        "get_runtime_limit",
        classmethod(lambda cls, key: _raised_limit(key)),
    )
    assert resolve_agent_max_iterations() == 800


def test_browser_login_intent_is_detected():
    from internal.service.assistant_agent_service import AssistantAgentService

    assert (
        AssistantAgentService._is_browser_interaction_request(
            "帮我登录 commandcode.ai 查看账户余额"
        )
        is True
    )
    assert (
        AssistantAgentService._is_browser_interaction_request("今天北京天气怎么样")
        is False
    )
    assert (
        AssistantAgentService._is_browser_interaction_request(
            "账号 a1623884620@qq.com 是什么"
        )
        is False
    )
