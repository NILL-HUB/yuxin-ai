"""主动澄清元工具单测：只产出结构化 user_action，不执行副作用。"""
import json

from internal.core.agent.meta_tools.clarification_tool import build_clarification_tool


def test_clarification_tool_returns_structured_user_action():
    tool = build_clarification_tool()
    result = json.loads(
        tool.invoke(
            {
                "question": "你要整理哪一份会议记录？",
                "options": ["产品评审", "周会", "客户沟通"],
            }
        )
    )
    assert result["ok"] is True
    assert result["user_action"] == {
        "type": "clarify",
        "question": "你要整理哪一份会议记录？",
        "options": ["产品评审", "周会", "客户沟通"],
        "allow_free_text": False,
    }


def test_clarification_tool_allows_free_text_without_options():
    tool = build_clarification_tool()
    result = json.loads(tool.invoke({"question": "你希望提醒到哪个渠道？", "options": []}))
    assert result["user_action"]["allow_free_text"] is True
    assert result["user_action"]["options"] == []


def test_clarification_tool_rejects_empty_question():
    tool = build_clarification_tool()
    result = json.loads(tool.invoke({"question": "   ", "options": []}))
    assert result["ok"] is False
    assert "question" in result["error"]
