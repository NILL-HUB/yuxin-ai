from __future__ import annotations

from langchain_core.messages import SystemMessage

from internal.core.agent.prompt_cache import (
    apply_cache_breakpoint,
    supports_explicit_prompt_cache,
)


class _AnthropicLike:
    _llm_type = "anthropic-chat"


class _OpenAILike:
    _llm_type = "openai-chat"


def test_supports_explicit_prompt_cache_should_detect_anthropic_only():
    assert supports_explicit_prompt_cache(_AnthropicLike()) is True
    assert supports_explicit_prompt_cache(_OpenAILike()) is False


def test_apply_cache_breakpoint_should_wrap_plain_text():
    message = apply_cache_breakpoint(SystemMessage(content="系统提示"))

    assert isinstance(message.content, list)
    assert message.content == [
        {
            "type": "text",
            "text": "系统提示",
            "cache_control": {"type": "ephemeral"},
        }
    ]


def test_apply_cache_breakpoint_should_mark_last_text_block():
    message = apply_cache_breakpoint(
        SystemMessage(
            content=[
                {"type": "text", "text": "第一段"},
                {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
                {"type": "text", "text": "最后一段"},
            ]
        )
    )

    assert message.content[0] == {"type": "text", "text": "第一段"}
    assert "cache_control" not in message.content[1]
    assert message.content[2]["cache_control"] == {"type": "ephemeral"}


def test_apply_cache_breakpoint_should_keep_empty_content_unchanged():
    message = SystemMessage(content="")

    assert apply_cache_breakpoint(message).content == ""
