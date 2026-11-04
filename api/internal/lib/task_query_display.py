"""任务文本展示：把内部执行提示词还原成用户能看懂的原话。"""

from __future__ import annotations

SCHEDULE_EXECUTION_PREFIX = (
    "现在是定时任务的执行时刻。下面这项任务已经设置好，触发时间已到；"
    "请直接执行任务内容，不要再次创建、修改、确认或解释定时任务，"
    "也不要询问是否需要设置提醒。\n\n"
)
RECONCILE_PREFIX = "对账多退少补"


def build_schedule_execution_query(prompt: str) -> str:
    """给定时任务描述加上执行上下文，避免模型把执行当成“创建提醒”。"""
    return f"{SCHEDULE_EXECUTION_PREFIX}{prompt or ''}".strip()


def display_task_query(text: str | None) -> str:
    """任务/账单展示用文本：去内部前缀、去注入记忆，对账行给可读文案。"""
    value = str(text or "").strip()
    if not value:
        return value
    if value.startswith(SCHEDULE_EXECUTION_PREFIX):
        value = value[len(SCHEDULE_EXECUTION_PREFIX):].strip()
    if value.startswith(RECONCILE_PREFIX):
        return "计费对账调整"
    try:
        # 延迟导入：turn_context 会加载提示词/时间模块，避免 lib 层循环。
        from internal.core.agent.turn_context import strip_turn_context

        value = strip_turn_context(value)
    except Exception:
        pass
    return value
