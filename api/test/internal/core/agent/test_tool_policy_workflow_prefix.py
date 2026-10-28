"""工作流组件（wf_）必须进入高风险确认链路。"""

from internal.core.agent.entities.tool_policy_entity import ToolPolicy


def test_workflow_tool_requires_confirmation_by_prefix():
    policy = ToolPolicy()

    assert policy.is_high_risk_tool("wf_weather_lookup") is True
    assert policy.requires_confirmation("wf_weather_lookup", {}) is True
    # 不是“每次必确认”的平台红线，用户/管理员仍可通过授权面管理
    assert policy.always_requires_confirmation("wf_weather_lookup") is False


def test_regular_tool_unaffected():
    policy = ToolPolicy()

    assert policy.is_high_risk_tool("read_file") is False
