"""任务文本展示：把内部执行提示词还原成用户能看懂的原话。"""

from __future__ import annotations

import re

SCHEDULE_EXECUTION_PREFIX = (
    "现在是定时任务的执行时刻。下面这项任务已经设置好，触发时间已到；"
    "请直接执行任务内容，不要再次创建、修改、确认或解释定时任务，"
    "也不要询问是否需要设置提醒。\n\n"
)
# 带当前时刻的版本（2026-11-24 起定时任务执行默认带时间）：
# 定时任务此前只知道「执行时刻到了」，不知道今天几号/几点，回答里容易写错日期。
SCHEDULE_EXECUTION_PREFIX_WITH_TIME = (
    "现在是定时任务的执行时刻（当前时间：{current_time}）。下面这项任务已经设置好，触发时间已到；"
    "请直接执行任务内容，不要再次创建、修改、确认或解释定时任务，"
    "也不要询问是否需要设置提醒。\n\n"
)
# 展示侧统一剥离：兼容带时间/不带时间两种前缀（时间行含括号与冒号，不能用 startswith）。
_SCHEDULE_PREFIX_RE = re.compile(r"^现在是定时任务的执行时刻[^\n]*\n\n")
RECONCILE_PREFIX = "对账多退少补"
# 澄清续答的包装：见 ClarificationContextService.build_query，末尾一定带用户原话。
CLARIFICATION_PREFIX = "（上一轮你向用户提问："
CLARIFICATION_USER_MARKER = "用户原话："
# 审批续跑指令：见 ApprovalResumeService.build_directive，末尾可能带原始诉求。
APPROVAL_RESUME_PREFIX = "（系统）用户已在审批中心确认执行"
APPROVAL_RESUME_QUERY_MARKER = "原始诉求："


def build_schedule_execution_query(prompt: str, current_time: str = "") -> str:
    """给定时任务描述加上执行上下文（含当前时刻），避免模型把执行当成“创建提醒”。"""
    prefix = (
        SCHEDULE_EXECUTION_PREFIX_WITH_TIME.format(current_time=current_time)
        if current_time
        else SCHEDULE_EXECUTION_PREFIX
    )
    return f"{prefix}{prompt or ''}".strip()


def display_task_query(text: str | None) -> str:
    """任务/账单展示用文本：去内部前缀、去注入记忆，对账行给可读文案。"""
    value = str(text or "").strip()
    if not value:
        return value
    # 兼容带时间/不带时间两种执行前缀（同一正则剥离，避免两处判断漂移）
    value = _SCHEDULE_PREFIX_RE.sub("", value, count=1).strip()
    if value.startswith(RECONCILE_PREFIX):
        return "计费对账调整"
    if value.startswith(CLARIFICATION_PREFIX):
        # 澄清续答：展示用户本轮回答，而不是上一轮问题 + 续答指令。
        _, separator, tail = value.rpartition(CLARIFICATION_USER_MARKER)
        if separator and tail.strip():
            value = tail.strip()
    if value.startswith(APPROVAL_RESUME_PREFIX):
        # 审批续跑：展示被续跑的原始诉求，而不是续跑指令本身。
        _, separator, tail = value.rpartition(APPROVAL_RESUME_QUERY_MARKER)
        if separator and tail.strip():
            value = tail.strip()
    try:
        # 延迟导入：turn_context 会加载提示词/时间模块，避免 lib 层循环。
        from internal.core.agent.turn_context import strip_turn_context

        value = strip_turn_context(value)
    except Exception:
        pass
    return value
