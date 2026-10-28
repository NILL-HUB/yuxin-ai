"""microcompact 单测：清理旧工具结果、保留最近组、tool pair 完整。"""
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from internal.core.context_compression.microcompact import (
    CLEARED_TOOL_RESULT_PREFIX,
    maybe_clear_old_tool_results,
    maybe_clear_old_tool_results_dict,
)


def _round(index: int, payload: str = "x" * 800):
    call_id = f"call_{index}"
    return [
        HumanMessage(content=f"q{index}"),
        AIMessage(
            content="",
            tool_calls=[{"id": call_id, "name": "search", "args": {"i": index}}],
        ),
        ToolMessage(content=payload, tool_call_id=call_id, name="search"),
    ]


def test_keeps_recent_groups_and_clears_older():
    messages = []
    for i in range(6):
        messages.extend(_round(i))

    result = maybe_clear_old_tool_results(
        messages, keep_recent_groups=2, min_token_savings=10
    )

    assert result.applied is True
    assert result.cleared_count == 4
    tool_messages = [m for m in result.messages if isinstance(m, ToolMessage)]
    cleared = [
        m for m in tool_messages if m.content.startswith(CLEARED_TOOL_RESULT_PREFIX)
    ]
    assert len(cleared) == 4
    # 最近两组原文保留；tool_call_id 不丢，保证 tool_use/tool_result 配对。
    assert [m.tool_call_id for m in tool_messages] == [f"call_{i}" for i in range(6)]
    assert tool_messages[-1].content == "x" * 800
    assert result.tokens_saved > 0


def test_noop_when_groups_within_keep_limit():
    messages = []
    for i in range(2):
        messages.extend(_round(i))

    result = maybe_clear_old_tool_results(
        messages, keep_recent_groups=5, min_token_savings=10
    )

    assert result.applied is False
    assert result.messages == messages


def test_noop_when_savings_below_threshold():
    messages = []
    for i in range(6):
        messages.extend(_round(i, payload="short"))

    result = maybe_clear_old_tool_results(
        messages, keep_recent_groups=1, min_token_savings=100000
    )

    assert result.applied is False


def test_dict_messages_are_projected_without_mutating_input():
    messages = []
    for i in range(4):
        call_id = f"call_{i}"
        messages.extend(
            [
                {"role": "user", "content": f"q{i}"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": "search", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": call_id, "content": "y" * 600},
            ]
        )

    projected = maybe_clear_old_tool_results_dict(
        messages, keep_recent_groups=1, min_token_savings=10
    )

    assert projected is not messages
    assert messages[-1]["content"] == "y" * 600  # 原列表不变
    assert projected[-1]["content"] == "y" * 600
    assert projected[2]["content"].startswith(CLEARED_TOOL_RESULT_PREFIX)
