"""相对时间归一化（单一权威）。

## 为什么需要（2026-11-24 I-001 实测）

用户的记忆原文是「帮我记一下：后天上午十点交周报」（created_at 2026-11-21），
库里没有任何绝对日期锚点。后续召回时模型只能自己换算，实测把「今天 10:00
（已过）」的任务说成「明天上午十点」；用户追问来源后模型又无法自证。

本模块在**写入时一次性**把相对时间表述替换为「绝对日期（原词）+ 时刻」：

    「后天上午十点交周报」→「2026-11-26（后天）10:00交周报」

保留原词是为了不丢语义（用户/模型都能看懂「后天」指的是哪一天），
绝对日期则作为唯一可核对的锚点。展示侧不必再换算。

## 支持的范围

- 日期词：今天/今日/明天/明日/后天/大后天/昨天/昨日/前天/大前天
- 周：本周X/这周X/下周X/上周X（含「星期」「礼拜」写法）
- 偏移：X 分钟后 / X 小时后 / X 天后（支持中文数字与「之后/以后」）
- 时刻：可选跟在日期词后，支持「上午十点」「下午三点半」「晚上8点」
  「10:30」等形式

## 设计约束

- 纯函数、无 IO：基准时间由调用方传入（默认 ``business_now()``），
  便于单测固定时间；
- 幂等：输出里的「（后天）」被括号包裹，二次归一化会被负向断言跳过；
- 宁缺毋滥：没有明确时间词、或只有裸「周X」（缺本/下/上，语义有歧义）
  的文本原样返回，不做任何猜测。
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime, time, timedelta

logger = logging.getLogger(__name__)

__all__ = [
    "business_date_text",
    "business_datetime_text",
    "normalize_relative_time",
    "to_business_datetime",
]

# ---------------------------------------------------------------------------
# 词表与正则
# ---------------------------------------------------------------------------
_CN_NUM = "零〇一二两三四五六七八九十"
_NUM_TOKEN = rf"(?:\d{{1,3}}|[{_CN_NUM}]{{1,3}})"

# 顺序敏感：长词在前（「大后天」必须先于「后天」匹配）
_DATE_WORD = "大前天|大后天|今天|今日|今儿|明天|明日|明儿|昨天|昨日|前天|后天"
_WEEK_WORD = r"(?:本|这|下|上)(?:周|星期|礼拜)[一二三四五六日天1-7]"
_OFFSET_WORD = rf"{_NUM_TOKEN}\s*(?:分钟|个小时|小时|天)(?:之后|以后|后)"
_BASE = rf"(?:{_DATE_WORD}|{_WEEK_WORD}|{_OFFSET_WORD})"

_PERIOD = r"凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜里|晚间|晚"
_CLOCK = (
    rf"(?:(?P<colon_time>\d{{1,2}}[:：]\d{{2}})"
    rf"|(?P<hour>{_NUM_TOKEN})\s*[点时]"
    rf"(?:(?P<half>半|一刻|三刻|整)|(?P<minute>{_NUM_TOKEN})\s*分?)?)"
)
# 时刻是**可选**的；但「period」只有跟随时刻时才被吞掉，
# 否则「后天上午的会议」会丢掉「上午」。
_TIME_SUFFIX = rf"(?:\s*(?P<period>{_PERIOD})?\s*{_CLOCK})?"

# 负向断言：
# - ``(?<![（(每第])``：跳过已被本函数归一化的「（后天）」（幂等）、
#   「每天/每周」这类频率词、以及「第X天」；
_RELATIVE_RE = re.compile(
    rf"(?<![（(每第])(?P<base>{_BASE}){_TIME_SUFFIX}"
)

_DATE_OFFSETS = {
    "今天": 0,
    "今日": 0,
    "今儿": 0,
    "明天": 1,
    "明日": 1,
    "明儿": 1,
    "后天": 2,
    "大后天": 3,
    "昨天": -1,
    "昨日": -1,
    "前天": -2,
    "大前天": -3,
}
_WEEKDAY_INDEX = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
    "1": 0,
    "2": 1,
    "3": 2,
    "4": 3,
    "5": 4,
    "6": 5,
    "7": 6,
}
_WEEK_RE = re.compile(r"(本|这|下|上)(?:周|星期|礼拜)([一二三四五六日天1-7])")
_WEEK_SCOPE_OFFSET = {"本": 0, "这": 0, "下": 1, "上": -1}
_OFFSET_RE = re.compile(
    rf"({_NUM_TOKEN})\s*(分钟|个小时|小时|天)(?:之后|以后|后)"
)

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def _parse_number(token: str) -> int | None:
    """解析阿拉伯数字或常见中文数字（含「二十三」「十五」这类十位写法）。"""
    text = str(token or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if "十" in text:
        head, _, tail = text.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    value = 0
    for char in text:
        digit = _CN_DIGITS.get(char)
        if digit is None:
            return None
        value = value * 10 + digit
    return value


def _parse_clock(match: re.Match) -> tuple[int, int] | None:
    """从匹配结果里取出（时, 分）；没有时刻返回 None。"""
    colon_time = match.group("colon_time")
    if colon_time:
        hour_text, minute_text = re.split(r"[:：]", colon_time)
        return int(hour_text), int(minute_text)
    hour_text = match.group("hour")
    if hour_text is None:
        return None
    hour = _parse_number(hour_text)
    if hour is None:
        return None
    half = match.group("half")
    if half == "半":
        minute = 30
    elif half == "一刻":
        minute = 15
    elif half == "三刻":
        minute = 45
    elif half == "整":
        minute = 0
    else:
        minute_text = match.group("minute")
        minute = _parse_number(minute_text) if minute_text else 0
        if minute is None:
            return None
    if not (0 <= hour <= 23) or not (0 <= minute <= 59):
        return None
    return hour, minute


def _apply_period(hour: int, minute: int, period: str | None) -> tuple[int, int, int]:
    """时段 → 24 小时制；返回 (hour, minute, day_shift)。"""
    if not period:
        return hour, minute, 0
    if period == "凌晨":
        if hour == 12:
            hour = 0
    elif period == "中午":
        # 「中午一点」= 13:00；「中午十二点」= 12:00
        if 1 <= hour <= 3:
            hour += 12
    elif period in ("下午", "傍晚", "晚上", "夜里", "晚间", "晚"):
        if hour == 12:
            # 「晚上十二点」是次日 00:00
            hour = 0
            return hour, minute, 1
        if hour < 12:
            hour += 12
    return hour, minute, 0


def _resolve_base(
    base: str, now: datetime
) -> tuple[date, str, datetime | None, str]:
    """解析日期/周/偏移词。

    Returns:
        (目标日期, 原词, 偏移量词算出的具体时刻或 None, 偏移单位)
    """
    if base in _DATE_OFFSETS:
        return (
            now.date() + timedelta(days=_DATE_OFFSETS[base]),
            base,
            None,
            "",
        )
    week = _WEEK_RE.fullmatch(base)
    if week:
        scope, weekday = week.group(1), week.group(2)
        monday = now.date() - timedelta(days=now.weekday())
        target = monday + timedelta(
            days=7 * _WEEK_SCOPE_OFFSET[scope] + _WEEKDAY_INDEX[weekday]
        )
        return target, base, None, ""
    offset = _OFFSET_RE.fullmatch(base)
    if offset:
        value = _parse_number(offset.group(1)) or 0
        unit = offset.group(2)
        if unit == "分钟":
            return now.date(), base, now + timedelta(minutes=value), unit
        if unit in ("小时", "个小时"):
            return now.date(), base, now + timedelta(hours=value), unit
        return now.date() + timedelta(days=value), base, None, unit
    # 理论上不可达：正则只会匹配上面几类
    return now.date(), base, None, ""


def _replace(match: re.Match, now: datetime) -> str:
    base = match.group("base")
    target_date, label, offset_moment, _unit = _resolve_base(base, now)
    clock = _parse_clock(match)
    detail_moment = offset_moment

    if clock is not None:
        hour, minute, day_shift = _apply_period(clock[0], clock[1], match.group("period"))
        target_date = target_date + timedelta(days=day_shift)
        detail_moment = datetime.combine(
            target_date, time(hour=hour, minute=minute)
        ).replace(tzinfo=now.tzinfo)
    elif offset_moment is not None:
        target_date = offset_moment.date()
    else:
        # 时刻片段被正则匹配到但无法解析（如「25点」「99:99」）：只加日期锚点，
        # 原片段原样保留，绝不因为解析失败而吞掉用户原文。
        suffix = match.group(0)[len(base):].strip()
        if suffix:
            return f"{target_date.isoformat()}（{label}）{suffix}"

    date_text = target_date.isoformat()
    if detail_moment is not None:
        return f"{date_text}（{label}）{detail_moment.strftime('%H:%M')}"
    return f"{date_text}（{label}）"


def normalize_relative_time(text: str, now: datetime | None = None) -> str:
    """把文本中的相对时间表述替换为「绝对日期（原词）[时刻]」。

    Args:
        text: 待归一化文本（记忆 content / 日记 summary 等）。
        now: 基准时间；默认 ``business_now()``（业务时区）。无时区信息时按原样使用。

    Returns:
        替换后的文本；无相对时间词时原样返回。
    """
    value = str(text or "")
    if not value:
        return value
    moment = now
    if moment is None:
        from internal.core.agent.business_time import business_now

        moment = business_now()
    if moment.tzinfo is None:
        # 调用方显式传 naive 时间时按其字面日期/时刻解释，不偷偷按 UTC 平移。
        moment = moment.replace(tzinfo=UTC)
    try:
        return _RELATIVE_RE.sub(lambda m: _replace(m, moment), value)
    except Exception:
        logger.warning("相对时间归一化失败，保留原文", exc_info=True)
        return value


# ---------------------------------------------------------------------------
# 展示侧：把存储时间转成业务时区日期
# ---------------------------------------------------------------------------
def to_business_datetime(value, tz=None) -> datetime | None:
    """把记忆/任务时间转成业务时区 datetime。

    存储语义：PG/Neo4j 的 ``created_at`` 多为 UTC naive（``datetime.now(UTC)``
    去掉 tzinfo）。naive 值一律按 UTC 解释；字符串按 ISO 解析；解析失败返回 None。
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, (datetime, date)):
        # Neo4j 驱动返回的是 neo4j.time.DateTime / Date（不是 stdlib 类型），
        # 其 to_native() 可转成 datetime/date；转不了按无效值处理。
        converter = getattr(value, "to_native", None)
        if callable(converter):
            try:
                value = converter()
            except Exception:
                return None
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, time.min, tzinfo=UTC)
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    target_tz = tz
    if target_tz is None:
        from internal.core.agent.business_time import business_now

        target_tz = business_now().tzinfo
    try:
        return value.astimezone(target_tz) if target_tz is not None else value
    except Exception:
        return value


def business_date_text(value, tz=None) -> str:
    """存储时间 → 业务时区 ``YYYY-MM-DD``；无效值返回空串。"""
    moment = to_business_datetime(value, tz=tz)
    return moment.strftime("%Y-%m-%d") if moment is not None else ""


def business_datetime_text(value, tz=None) -> str:
    """存储时间 → 业务时区 ``YYYY-MM-DD HH:MM``；无效值返回空串。"""
    moment = to_business_datetime(value, tz=tz)
    return moment.strftime("%Y-%m-%d %H:%M") if moment is not None else ""
