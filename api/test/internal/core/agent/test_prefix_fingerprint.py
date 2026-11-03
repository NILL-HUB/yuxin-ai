from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from internal.core.agent.prefix_fingerprint import build_prefix_fingerprint


def test_prefix_fingerprint_should_ignore_history_growth():
    system = SystemMessage(content="固定系统提示")
    before = [system, HumanMessage(content="第一轮")]
    after = [
        system,
        HumanMessage(content="第一轮"),
        AIMessage(content="第一轮回答"),
        HumanMessage(content="第二轮"),
    ]

    assert build_prefix_fingerprint(before) == build_prefix_fingerprint(after)


def test_prefix_fingerprint_should_change_when_system_changes():
    base = [SystemMessage(content="固定系统提示")]
    changed = [SystemMessage(content="固定系统提示\n当前时间：2026-11-03")]

    assert build_prefix_fingerprint(base) != build_prefix_fingerprint(changed)


def test_prefix_fingerprint_should_be_tool_order_insensitive():
    tools_a = [
        {"name": "alpha", "description": "A", "parameters": {"type": "object"}},
        {"name": "beta", "description": "B", "parameters": {"type": "object"}},
    ]
    tools_b = list(reversed(tools_a))

    assert build_prefix_fingerprint([], tools_a) == build_prefix_fingerprint([], tools_b)


def test_prefix_fingerprint_should_change_when_tool_schema_changes():
    tools_a = [{"name": "alpha", "description": "A", "parameters": {"type": "object"}}]
    tools_b = [
        {
            "name": "alpha",
            "description": "A",
            "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
        }
    ]

    assert build_prefix_fingerprint([], tools_a) != build_prefix_fingerprint([], tools_b)


def test_prefix_fingerprint_should_be_stable_across_calls():
    messages = [SystemMessage(content="固定系统提示")]
    tools = [{"name": "alpha", "description": "A", "parameters": {"type": "object"}}]

    assert build_prefix_fingerprint(messages, tools) == build_prefix_fingerprint(
        messages, tools
    )


def test_prefix_fingerprint_should_ignore_cache_control_blocks():
    """Anthropic 缓存断点只改变传输层标记，不应改变前缀指纹。"""
    plain = [SystemMessage(content="固定系统提示")]
    blocks = [
        SystemMessage(
            content=[
                {
                    "type": "text",
                    "text": "固定系统提示",
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        )
    ]

    assert build_prefix_fingerprint(plain) == build_prefix_fingerprint(blocks)
