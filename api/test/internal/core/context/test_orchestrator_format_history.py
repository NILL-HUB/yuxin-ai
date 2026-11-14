"""ContextOrchestrator.format_history_text：指挥官可读的历史文本。"""
from langchain_core.messages import AIMessage, HumanMessage

from internal.core.context.orchestrator import format_history_text


def test_format_history_text_pairs_user_and_assistant():
    text = format_history_text(
        [
            HumanMessage(content="列出文件"),
            AIMessage(content="1. 产物\n2. _ref_doc(1).txt"),
        ]
    )

    assert text == "用户：列出文件\n助手：1. 产物\n2. _ref_doc(1).txt"


def test_format_history_text_keeps_only_recent_turns():
    messages = []
    for index in range(10):
        messages.append(HumanMessage(content=f"问题{index}"))
        messages.append(AIMessage(content=f"回答{index}"))

    text = format_history_text(messages, max_turns=2)

    assert "问题8" in text and "问题9" in text
    assert "问题0" not in text


def test_format_history_text_truncates_to_char_budget():
    text = format_history_text(
        [HumanMessage(content="问" * 5000), AIMessage(content="答" * 5000)],
        max_chars=200,
    )

    assert len(text) <= 200


def test_format_history_text_handles_multimodal_content():
    text = format_history_text(
        [
            HumanMessage(
                content=[
                    {"type": "text", "text": "这张图里是什么"},
                    {"type": "image_url", "image_url": {"url": "https://x/y.png"}},
                ]
            ),
            AIMessage(content="是一份周报"),
        ]
    )

    assert "这张图里是什么" in text
    assert "是一份周报" in text


def test_format_history_text_returns_empty_for_no_messages():
    assert format_history_text(None) == ""
    assert format_history_text([]) == ""
