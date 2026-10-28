"""token 估算与基线解析单测。"""
from langchain_core.messages import AIMessage, HumanMessage

from internal.core.memory.token_estimate import (
    estimate_message_tokens,
    estimate_messages_tokens,
    estimate_text_tokens,
    resolve_baseline_tokens,
)


def test_estimate_text_tokens_conservative_divisor():
    assert estimate_text_tokens("") == 0
    assert estimate_text_tokens("abc") == 1
    assert estimate_text_tokens("a" * 300) == 100


def test_tool_call_input_is_counted():
    message = AIMessage(
        content="",
        tool_calls=[
            {"id": "1", "name": "search", "args": {"q": "a" * 300}}
        ],
    )

    assert estimate_message_tokens(message) >= 100


def test_reasoning_blocks_are_counted():
    message = AIMessage(
        content=[
            {"type": "reasoning", "text": "r" * 90},
            {"type": "text", "text": "answer"},
        ]
    )

    assert estimate_message_tokens(message) >= 30


def test_provider_baseline_only_estimates_increment():
    messages = [HumanMessage(content="a" * 300)]

    total, source = resolve_baseline_tokens(10000, messages)

    assert source == "provider_usage"
    assert total > 10000
    assert total < 10000 + 200


def test_estimate_fallback_without_provider_usage():
    messages = [HumanMessage(content="a" * 300)]

    total, source = resolve_baseline_tokens(None, messages)

    assert source == "estimate"
    assert total == estimate_messages_tokens(messages)
