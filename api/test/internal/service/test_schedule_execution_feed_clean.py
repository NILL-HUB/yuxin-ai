"""定时任务动态流结果净化：系统失败/交接文本不算任务产出。"""

from internal.service.schedule_execution_service import ScheduleExecutionService


def test_failure_only_result_is_downgraded():
    success, summary, error = ScheduleExecutionService._clean_feed_result(
        True,
        "当前会话在云端执行，但你还没有选择桌面设备。本机操作必须先选择一台设备"
        "（或使用桌面客户端）后重试；云端只会执行浏览器等云端能力。",
        "",
    )

    assert success is False
    assert summary == ""
    assert error == "任务未完成"


def test_mixed_answer_keeps_real_output_and_drops_failure_paragraph():
    success, summary, _ = ScheduleExecutionService._clean_feed_result(
        True,
        "本周已整理 3 条要点。\n\n任务已停止：不会再用终端、沙箱或静态抓取替代执行。"
        "请先在桌面端启动并登录后重试，或告诉我改用其他方案。",
        "",
    )

    assert success is True
    assert "3 条要点" in summary
    assert "任务已停止" not in summary


def test_real_error_is_kept_when_it_is_not_system_narration():
    success, summary, error = ScheduleExecutionService._clean_feed_result(
        False, "", "数据源返回 500，本次未生成结果"
    )

    assert success is False
    assert summary == ""
    assert "数据源返回 500" in error
