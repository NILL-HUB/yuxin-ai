"""底层任务状态 → 用户可读文案（单一权威，2026-12-10）。

工作项（审批中心「工作项」）的 `state_reason` 会直接展示给用户。此前两处写入
把内部枚举拼进文案：

- `对账：chat run 状态 failed`（work_item_service.reconcile）
- `子任务状态：lost`（task_session_service.finish_*）

「对账」是内部机制名、`failed`/`lost` 是英文枚举，用户完全看不懂。本模块把
「底层状态」统一翻译成中文语义文案；未知值必须回退为可读文案（带上原值，
便于排障），**禁止把裸枚举直接给用户**。

注意：这里只负责**写入**文案（避免前端反向解析内部状态）。前端时间线里的
`from_state → to_state` 由 i18n 的 `approvals.workItems.states.*` 翻译。
"""
from __future__ import annotations

from typing import Any

#: 工作项种类（与 work_item_service 的 KIND_* 对齐）
_KIND_LABELS = {
    "chat_run": "对话任务",
    "schedule_run": "定时任务运行",
    "task_session": "子任务",
    "tool_confirmation": "审批",
}

#: 底层状态 → 中文语义（各来源枚举不同，不能混用）
CHAT_RUN_STATUS_LABELS = {
    "queued": "排队中",
    "running": "执行中",
    "completed": "已完成",
    "failed": "已失败",
    "cancelled": "已取消",
    "lost": "已中断",
}
TASK_SESSION_STATUS_LABELS = {
    "running": "执行中",
    "completed": "已完成",
    "failed": "已失败",
    "cancelled": "已取消",
    # lost = 执行进程已不在、结果可能不完整（不是失败判定）
    "lost": "已中断",
}
SCHEDULE_RUN_STATUS_LABELS = {
    "pending": "等待执行",
    "running": "执行中",
    "success": "已成功",
    "failed": "已失败",
    "cancelled": "已取消",
    "skipped": "已跳过",
}
TOOL_CONFIRMATION_STATUS_LABELS = {
    "pending": "待确认",
    "confirmed": "已确认",
    "cancelled": "已取消",
    "expired": "已过期",
}

_STATUS_LABELS_BY_KIND = {
    "chat_run": CHAT_RUN_STATUS_LABELS,
    "schedule_run": SCHEDULE_RUN_STATUS_LABELS,
    "task_session": TASK_SESSION_STATUS_LABELS,
    "tool_confirmation": TOOL_CONFIRMATION_STATUS_LABELS,
}


def status_label(kind: str, status: Any) -> str:
    """把底层任务状态翻译成中文；未知值带上原值（可排障、不裸露枚举）。"""
    raw = str(status or "").strip()
    labels = _STATUS_LABELS_BY_KIND.get(str(kind or ""), {})
    if raw in labels:
        return labels[raw]
    return f"未知状态（{raw or '空'}）"


def kind_label(kind: str) -> str:
    return _KIND_LABELS.get(str(kind or ""), "任务")


def describe_reconcile(kind: str, status: Any) -> str:
    """系统核对导致工作项状态同步时的用户可读原因。

    例：「系统核对：底层对话任务状态为「已失败」，工作项已同步更新」
    """
    return (
        f"系统核对：底层{kind_label(kind)}状态为「{status_label(kind, status)}」，"
        "工作项已同步更新"
    )


def describe_chat_run_transition(status: Any) -> str:
    """对话 run 终态同步到工作项时的可读原因。

    例：「对话任务已完成」/「对话任务已失败」/「对话任务已取消」
    """
    raw = str(status or "").strip()
    if raw == "completed":
        return "对话任务已完成"
    if raw == "failed":
        return "对话任务已失败"
    if raw == "cancelled":
        return "对话任务已取消"
    if raw == "lost":
        return "对话任务已中断（结果可回查）"
    return f"对话任务状态更新为「{status_label('chat_run', raw)}」"


def describe_task_session_transition(status: Any) -> str:
    """子任务状态变化写入工作项时间线时的可读原因。

    例：「子任务已中断（执行进程已不在，可回查已有结果）」
    """
    raw = str(status or "").strip()
    if raw == "lost":
        return "子任务已中断（执行进程已不在，可回查已有结果）"
    if raw == "failed":
        return "子任务已失败（可回查已有结果）"
    if raw == "completed":
        return "子任务已完成"
    if raw == "cancelled":
        return "子任务已取消"
    if raw == "running":
        return "子任务开始执行"
    return f"子任务状态更新为「{status_label('task_session', raw)}」"
