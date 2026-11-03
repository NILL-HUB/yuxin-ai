from __future__ import annotations

from internal.core.agent.turn_context import (
    build_turn_context,
    prepend_turn_context,
    strip_empty_memory_blocks,
)


def test_strip_empty_memory_blocks_should_remove_blank_placeholders_only():
    template = (
        "规则正文\n\n<预设提示>\npreset\n</预设提示>\n\n"
        "<长期记忆>\n\n</长期记忆>\n\n<用户长期记忆>\n\n</用户长期记忆>\n\n其他说明"
    )

    result = strip_empty_memory_blocks(template)

    assert "长期记忆" not in result
    assert "预设提示" in result
    assert "preset" in result
    assert "其他说明" in result


def test_strip_empty_memory_blocks_should_keep_non_empty_blocks():
    template = "<用户长期记忆>\n用户喜欢简洁回答\n</用户长期记忆>"

    result = strip_empty_memory_blocks(template)

    assert "用户喜欢简洁回答" in result


def test_build_turn_context_should_keep_memory_out_of_system():
    context = build_turn_context(
        long_term_memory="上一段对话摘要",
        user_memory="用户偏好：中文",
    )

    assert "<长期记忆>" in context
    assert "上一段对话摘要" in context
    assert "<用户长期记忆>" in context
    assert "用户偏好：中文" in context
    assert "当前时间" in context


def test_build_turn_context_should_always_include_time_even_without_memory():
    context = build_turn_context()

    assert "长期记忆" not in context
    assert context


def test_prepend_turn_context_should_handle_plain_text():
    result = prepend_turn_context("原始问题", "动态上下文")

    assert result.startswith("动态上下文")
    assert result.endswith("原始问题")


def test_prepend_turn_context_should_handle_multimodal_content():
    images = [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]
    original = [{"type": "text", "text": "看图"}, *images]

    result = prepend_turn_context(original, "动态上下文")

    assert result[0] == {"type": "text", "text": "动态上下文"}
    assert result[1:] == original
