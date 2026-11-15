"""定时任务动态流结果净化：系统失败/交接文本不算任务产出。"""

from internal.service.schedule_execution_service import ScheduleExecutionService


def test_failure_only_result_is_downgraded():
    success, summary, error = ScheduleExecutionService._clean_feed_result(
        True,
        "这一步需要在你的电脑上执行：请先在设备列表里选一台设备，或打开桌面客户端。",
        "",
    )

    assert success is False
    assert summary == ""
    assert error == "任务未完成"


def test_mixed_answer_keeps_real_output_and_drops_failure_paragraph():
    success, summary, _ = ScheduleExecutionService._clean_feed_result(
        True,
        "本周已整理 3 条要点。\n\n这一轮我先停在这里，不会绕开它硬做。"
        "你准备好后告诉我继续。",
        "",
    )

    assert success is True
    assert "3 条要点" in summary
    assert "我先停在这里" not in summary


def test_real_error_is_kept_when_it_is_not_system_narration():
    success, summary, error = ScheduleExecutionService._clean_feed_result(
        False, "", "数据源返回 500，本次未生成结果"
    )

    assert success is False
    assert summary == ""
    assert "数据源返回 500" in error
