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


def test_display_strips_clarification_wrapper():
    text = (
        "（上一轮你向用户提问：要把「天河七号项目」相关记忆全清掉吗？（可选：是 / 否）\n"
        "用户本轮回答：忘掉我关于天河七号项目的记忆。\n"
        "请把这个回答视为对上述问题的补充并继续原任务；"
        "如果用户明显在开启一个无关的新任务，则忽略这段上下文。）\n"
        "用户原话：忘掉我关于天河七号项目的记忆。"
    )
    assert display_task_query(text) == "忘掉我关于天河七号项目的记忆。"


def test_display_strips_approval_resume_wrapper_and_memory():
    text = (
        "（系统）用户已在审批中心确认执行「删除文件」。"
        "请立即调用工具 `delete_file` 完成该操作，参数：{}。"
        "不要再询问用户，也不要重新规划其他任务。"
        "原始诉求：<用户长期记忆>\n- 习惯：抄经\n</用户长期记忆>\n\n"
        "把上周的临时文件删掉。"
    )
    assert display_task_query(text) == "把上周的临时文件删掉。"
