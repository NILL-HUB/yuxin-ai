"""业务时区时间上下文（单一权威）。

admin Agent 提示词、用户端 Agent 身份模板、``current_time`` 工具三处的时间来源
都必须经过本模块，避免「提示词说一个时间、工具返回另一个时间」的分裂
（历史缺陷：用户端未注入当前时间，模型凭训练知识臆测日期，实测把定时任务答成
2026-10-07）。

时区事实源复用 ``schedule_task_service._app_timezone()``（admin
``runtime_limits.app_timezone`` → env ``APP_TIMEZONE`` → 内置默认），与定时任务
调度时区同源，不另建第二套解析。
"""
from __future__ import annotations

from datetime import UTC, datetime

__all__ = [
    "build_current_time_context",
    "business_now",
    "business_utc_offset_hours",
    "format_business_datetime",
    "format_current_time",
]

_WEEKDAYS = "周一周二周三周四周五周六周日"


def business_now() -> datetime:
    """业务时区当前时刻；时区解析失败回退 UTC（不让时区配置问题打断整轮对话）。"""
    from internal.service.schedule_task_service import _app_timezone

    try:
        return datetime.now(UTC).astimezone(_app_timezone())
    except Exception:
        return datetime.now(UTC)


def format_current_time(moment: datetime | None = None) -> str:
    """当前时间的人读文本（提示词注入用），如 ``2026-10-12 21:30:00 CST（周日）``。"""
    value = moment or business_now()
    weekday = _WEEKDAYS[value.weekday() * 2 : value.weekday() * 2 + 2]
    return f"{value.strftime('%Y-%m-%d %H:%M:%S')} {value.tzname() or 'UTC'}（{weekday}）"


def format_business_datetime(moment: datetime | None) -> str:
    """把系统存储的 UTC naive 时间转为业务时区人读文本（如 ``2026-12-18 09:30``）。"""
    if moment is None:
        return ""
    value = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    try:
        from internal.service.schedule_task_service import _app_timezone

        value = value.astimezone(_app_timezone())
    except Exception:
        pass
    return value.strftime("%Y-%m-%d %H:%M")


def business_utc_offset_hours(moment: datetime | None = None) -> int:
    """业务时区相对 UTC 的整小时偏移（``current_time`` 工具的默认时区）。"""
    value = moment or business_now()
    offset = value.utcoffset()
    if offset is None:
        return 8
    return int(offset.total_seconds() // 3600)


def build_current_time_context() -> str:
    """时间注入区段（各用户端路径统一追加到系统提示词末尾）。

    文案单一源 = 系统提示词库 ``current_time_context``（YAML seed，admin 可管理）；
    代码只负责把 ``{current_time}`` 替换为业务时区当前时间。**追加**而非写进各身份
    模板，有两个理由：① 文案只维护一份，不会在多个模板间漂移；② 管理员编辑身份
    模板时不会意外丢掉时间注入（注入由代码保证，不依赖模板内容）。

    用 ``str.replace`` 而不是 ``str.format``：该区段可能被管理员改写成含其它花括号
    （如示例 JSON）的文本，``format`` 会因未知占位符直接抛错。
    """
    from internal.service.system_prompt_library_service import SystemPromptLibraryService

    template = SystemPromptLibraryService().get_prompt_or_default("current_time_context")
    return str(template or "").replace("{current_time}", format_current_time()).strip()
