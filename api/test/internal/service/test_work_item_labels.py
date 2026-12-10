"""工作项状态文案测试（语义化守卫）。

用户能看到工作项的 `state_reason` 与时间线状态。此前两处把内部枚举直接拼给用户：
- `对账：chat run 状态 failed`
- `子任务状态：lost`
本测试锁住：对账原因与子任务原因必须中文可读，未知值必须带原值兜底、不得裸枚举。
"""
from __future__ import annotations

from internal.service import work_item_labels as labels


def test_reconcile_reason_is_chinese_and_explains_sync():
    reason = labels.describe_reconcile("chat_run", "failed")
    assert "系统核对" in reason
    assert "对话任务" in reason
    assert "已失败" in reason
    # 不得出现内部英文枚举或「对账」这类内部术语
    assert "chat run" not in reason
    assert "failed" not in reason
    assert "对账" not in reason


def test_reconcile_covers_all_kinds():
    assert "子任务" in labels.describe_reconcile("task_session", "lost")
    assert "定时任务运行" in labels.describe_reconcile("schedule_run", "success")
    assert "审批" in labels.describe_reconcile("tool_confirmation", "cancelled")


def test_task_session_lost_is_explained_with_recoverable_hint():
    reason = labels.describe_task_session_transition("lost")
    assert "已中断" in reason
    assert "可回查" in reason
    assert "lost" not in reason


def test_unknown_status_falls_back_with_raw_value():
    assert labels.status_label("chat_run", "weird") == "未知状态（weird）"
    assert labels.status_label("chat_run", "") == "未知状态（空）"
    # 未知 kind 也不能抛异常
    assert labels.describe_reconcile("unknown_kind", "x")
