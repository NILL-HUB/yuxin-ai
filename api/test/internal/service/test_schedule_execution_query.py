"""定时任务执行提示词：必须显式告知模型「现在执行」，不能再次建提醒。"""

from internal.service.schedule_execution_service import build_schedule_execution_query


def test_execution_query_marks_now_and_keeps_original_prompt():
    query = build_schedule_execution_query("每天上午9点提醒我整理当天待办")

    assert "现在是定时任务的执行时刻" in query
    assert "不要再次创建、修改、确认或解释定时任务" in query
    assert "每天上午9点提醒我整理当天待办" in query


def test_execution_query_handles_empty_prompt():
    query = build_schedule_execution_query("")

    assert "现在是定时任务的执行时刻" in query
