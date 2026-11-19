"""LLM 媒体抓取失败（media_fetch_failed）的剥离重试辅助函数测试。"""

from langchain_core.messages import HumanMessage, ToolMessage

from internal.service.language_model_service import (
    _is_media_fetch_error,
    _sanitize_media_messages,
)


def test_detects_media_fetch_errors():
    assert _is_media_fetch_error(RuntimeError("media_fetch_failed"))
    assert _is_media_fetch_error(RuntimeError("An image or video URL could not be downloaded"))
    assert not _is_media_fetch_error(RuntimeError("rate limit"))
    assert not _is_media_fetch_error(RuntimeError("context length exceeded"))


def test_sanitizes_image_blocks_in_positional_messages():
    message = HumanMessage(
        content=[
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": "https://cdn.example.com/a.png"}},
        ]
    )
    sanitized = _sanitize_media_messages(([message],), {})
    assert sanitized is not None
    new_args, new_kwargs = sanitized
    new_message = new_args[0][0]
    types = [block["type"] for block in new_message.content]
    assert "image_url" not in types
    assert any(block.get("text") == "[媒体已省略]" for block in new_message.content)


def test_sanitizes_kwargs_input_form():
    tool_message = ToolMessage(
        tool_call_id="call-1",
        content=[
            {"type": "text", "text": "工具结果"},
            {"type": "image_url", "image_url": {"url": "https://cdn.example.com/b.png"}},
        ],
        name="qwen_image_text_to_image",
    )
    sanitized = _sanitize_media_messages((), {"input": [tool_message]})
    assert sanitized is not None
    _, new_kwargs = sanitized
    assert "image_url" not in [block["type"] for block in new_kwargs["input"][0].content]


def test_returns_none_when_nothing_to_strip():
    plain = HumanMessage(content="纯文本")
    assert _sanitize_media_messages(([plain],), {}) is None
    assert _sanitize_media_messages((), {}) is None
    assert _sanitize_media_messages(("not-a-list",), {}) is None


def test_keeps_original_objects_untouched():
    message = HumanMessage(
        content=[{"type": "image_url", "image_url": {"url": "https://cdn.example.com/c.png"}}]
    )
    _sanitize_media_messages(([message],), {})
    assert message.content[0]["type"] == "image_url"
