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


def test_clarification_tool_collapses_multi_question_list():
    """模型把 5 条待确认清单塞进 question 时必须收敛成 1 个问题。

    实测（2026-11-30 生产）：用户说「帮我做一张海报」，模型回：
    1）用途？2）主体内容？3）尺寸？4）风格？5）要 Logo 吗？
    —— 小白用户面对 5 条清单会直接放弃。工具层强制收敛到第一条，
    并说明「其它先按常规处理」，用户只答一件事就能继续。
    """
    tool = build_clarification_tool()
    result = json.loads(
        tool.invoke(
            {
                "question": (
                    "做海报没问题，但有几项想先确认：\n"
                    "1）这张海报用来做什么？\n"
                    "2）主体内容有没有现成文案？\n"
                    "3）尺寸和形式？\n"
                    "4）风格偏好？\n"
                    "5）要不要加 Logo？"
                ),
                "options": [],
            }
        )
    )
    question = result["user_action"]["question"]
    assert question.count("？") <= 1, f"应只剩一个问句，实际：{question}"
    assert "其它细节我先按常规处理" in question
    assert "用来做什么" in question, "应保留第一个（最关键）问题"


def test_clarification_tool_keeps_single_question_intact():
    """单个问题（含选项）不能被误改成清单收敛形态。"""
    tool = build_clarification_tool()
    original = "你要整理哪一份会议记录？"
    result = json.loads(
        tool.invoke({"question": original, "options": ["产品评审", "周会"]})
    )
    assert result["user_action"]["question"] == original


def test_clarification_tool_keeps_question_with_inline_numbering_intact():
    """句内带「1）」但不是清单（没有换行分条）时不应被切。"""
    tool = build_clarification_tool()
    original = "你说的第 1）项是指上周那份吗？"
    result = json.loads(tool.invoke({"question": original, "options": []}))
    assert result["user_action"]["question"] == original
