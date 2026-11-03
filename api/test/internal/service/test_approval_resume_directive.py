"""审批续跑：必须还原原始诉求并明确携带已批准工具与参数。"""

from langchain_core.messages import HumanMessage

from internal.core.agent.user_progress import resolve_tool_label
from internal.service.approval_resume_service import ApprovalResumeService
from internal.service.tool_confirmation_service import extract_user_query_from_state


def test_extract_user_query_strips_memory_and_time_context():
    state = {
        "messages": [
            HumanMessage(
                content=(
                    "<用户长期记忆>\n# 用户记忆摘要\n- 习惯：每周三做抄经视频\n</用户长期记忆>\n\n"
                    "## 当前时间（重要）\n"
                    "- 当前时间：2026-11-04 04:06:16 CST（周三）\n"
                    "- 涉及日期/时间一律以此为准。\n\n"
                    "忘掉我每周三晚上做抄经视频这条记忆。"
                )
            )
        ]
    }

    assert extract_user_query_from_state(state) == "忘掉我每周三晚上做抄经视频这条记忆。"


def test_build_directive_includes_tool_name_and_args():
    directive = ApprovalResumeService.build_directive(
        tool_name="memory_remove",
        tool_input={"content": "每周三 抄经视频 小红书"},
        user_query="忘掉我每周三晚上做抄经视频这条记忆。",
    )

    assert "删除记忆" in directive
    assert "`memory_remove`" in directive
    assert '"content": "每周三 抄经视频 小红书"' in directive
    assert "不要再询问用户" in directive
    assert "原始诉求：忘掉我每周三晚上做抄经视频这条记忆。" in directive


def test_memory_remove_has_user_facing_label():
    assert resolve_tool_label("memory_remove") == "删除记忆"
