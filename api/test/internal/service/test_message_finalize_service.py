"""中断收尾的进度终态化（纯函数部分）。"""

from internal.service.message_finalize_service import (
    _stop_progress_payload,
    _target_message_status,
)


def test_stop_progress_payload_marks_running_tool_and_plan_steps():
    payload = {
        "stage": "plan",
        "status": "running",
        "steps": [
            {"text": "已完成", "status": "success"},
            {"text": "进行中", "status": "running"},
            {"text": "待执行", "status": "pending"},
        ],
        "narration": {"status": "running", "summary": "正在整理"},
    }

    updated, changed = _stop_progress_payload(payload)

    assert changed is True
    assert updated["status"] == "cancelled"
    assert [step["status"] for step in updated["steps"]] == [
        "success",
        "cancelled",
        "cancelled",
    ]
    assert updated["narration"]["status"] == "cancelled"


def test_stop_progress_payload_keeps_completed_payload_unchanged():
    payload = {"stage": "tool", "status": "success", "tool_label": "统一网页搜索"}

    updated, changed = _stop_progress_payload(payload)

    assert changed is False
    assert updated == payload


def test_target_message_status_maps_run_terminal_codes():
    assert _target_message_status("cancelled") == "stop"
    assert _target_message_status("timeout") == "timeout"
    assert _target_message_status("failed") == "error"


def test_message_status_for_failure_keeps_timeout_distinct():
    from internal.service.message_finalize_service import message_status_for_failure

    assert message_status_for_failure("failed", "timeout") == "timeout"
    assert message_status_for_failure("failed", "runtime") == "failed"
    assert message_status_for_failure("cancelled", "") == "cancelled"
