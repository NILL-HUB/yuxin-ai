from uuid import uuid4

from internal.core.agent.entities.agent_entity import (
    DEFAULT_AGENT_MAX_ITERATIONS,
    DEFAULT_AGENT_STALL_WARNING_SECONDS,
    AgentConfig,
    resolve_agent_hard_runtime_seconds,
    resolve_agent_max_iterations,
    resolve_agent_stall_warning_seconds,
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


def test_hard_runtime_and_stall_warning_defaults(monkeypatch):
    """硬上限默认关闭（0）；无进展提醒默认 15 分钟，二者都可被 admin 调整。"""
    assert DEFAULT_AGENT_STALL_WARNING_SECONDS == 900
    assert resolve_agent_hard_runtime_seconds() == 0

    def _hard(value):
        monkeypatch.setattr(
            GlobalControlConfigService,
            "get_config",
            classmethod(
                lambda cls, section: {"agent_hard_runtime_seconds": value}
            ),
        )
        return resolve_agent_hard_runtime_seconds()

    assert _hard(0) == 0
    assert _hard(600) == 600
    assert _hard(999999) == 86400

    def _stall(value):
        monkeypatch.setattr(
            GlobalControlConfigService,
            "get_runtime_limit",
            classmethod(
                lambda cls, key: value if key == "agent_stall_warning_seconds" else None
            ),
        )
        return resolve_agent_stall_warning_seconds()

    assert _stall(600) == 600
    assert _stall(10) == 60
    assert _stall(999999) == 86400
    assert _stall(None) == DEFAULT_AGENT_STALL_WARNING_SECONDS


def test_browser_login_intent_is_detected():
    from internal.service.assistant_agent_service import AssistantAgentService

    assert (
        AssistantAgentService._is_browser_interaction_request(
            "帮我登录 example.com 查看账户余额"
        )
        is True
    )
    assert (
        AssistantAgentService._is_browser_interaction_request("今天北京天气怎么样")
        is False
    )
    assert (
        AssistantAgentService._is_browser_interaction_request(
            "账号 user@example.com 是什么"
        )
        is False
    )
