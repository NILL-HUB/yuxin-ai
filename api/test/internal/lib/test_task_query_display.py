"""任务文本展示：账单/列表不能暴露内部执行前缀。"""

from internal.lib.task_query_display import (
    build_schedule_execution_query,
    display_task_query,
)


def test_display_strips_schedule_execution_prefix():
    wrapped = build_schedule_execution_query("每天上午9点提醒我整理待办")
    assert display_task_query(wrapped) == "每天上午9点提醒我整理待办"


def test_display_hides_reconcile_technical_row():
    assert display_task_query("对账多退少补 task=abc") == "计费对账调整"


def test_display_strips_memory_block():
    text = (
        "<用户长期记忆>\n# 用户记忆摘要\n- 习惯：抄经\n</用户长期记忆>\n\n"
        "## 当前时间（重要）\n- 当前时间：2026-11-04 04:06\n\n"
        "忘掉我每周三晚上做抄经视频这条记忆。"
    )
    assert display_task_query(text) == "忘掉我每周三晚上做抄经视频这条记忆。"
