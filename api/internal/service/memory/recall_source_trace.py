"""自我指涉查询的「可核对来源」追溯（系统数据，非模型推断）。

## 为什么需要（2026-11-24 I-001 实测）

用户新会话追问「你刚才说『明天上午十点那份周报』，这是从哪看到的？」。
``MemoryRecallPolicy`` 把它判为自我指涉，但注入的只有用户画像 Digest——
不含「刚提到的日程/任务」。模型手里没有任何可核对来源，于是把真实存在的
定时任务当成幻觉，回答「这个说法是我自己编的」。这比不召回更伤信任。

本模块在**自我指涉查询**的召回结果后追加一段系统数据：

- 未完成（enabled + active + 有 next_run_at）的定时任务（带绝对执行时间与记录日期）；
- 最近 3 天的日记条目（带记录日期）。

## 约束

- 条数上限 ``MAX_ITEMS``（5）；
- 机密内容（身份证/手机号/密码等）不进入该段：先脱敏，再按写入侧同一张
  敏感度正则表判定，命中即跳过；
- 任何查询失败只记日志、返回空串，绝不影响主召回链路；
- 只对用户主体生效（admin 主体没有 schedule_task / 用户日记）。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

logger = logging.getLogger(__name__)

__all__ = ["build_source_trace"]

MAX_ITEMS = 5
#: 自我指涉追溯只看最近 3 天日记：更早的流水由长期记忆召回负责
DIARY_DAYS = 3
#: 定时任务优先占位；剩余名额补日记
UPCOMING_TASK_LIMIT = 3
HEADER = "以下是可核对的真实记录（系统数据，非模型推断）："


def _utc_naive(value: datetime | None = None) -> datetime:
    """参考时间 → UTC naive（PG 时间列语义）。"""
    if value is None:
        return datetime.now(UTC).replace(tzinfo=None)
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _safe_text(text: str, limit: int) -> str:
    """脱敏 + 机密判定 + 截断；不可注入返回空串。"""
    value = " ".join(str(text or "").split())
    if not value:
        return ""
    try:
        from internal.security.text_redaction import redact_sensitive_text

        value = redact_sensitive_text(value)
    except Exception:
        logger.debug("来源追溯脱敏失败（保留原文前缀）", exc_info=True)
    try:
        from internal.service.memory.sensitivity import classify, is_confidential

        level, _types = classify(value)
        if is_confidential(level):
            return ""
    except Exception:
        logger.debug("来源追溯敏感度判定失败（按可注入处理）", exc_info=True)
    return value[:limit]


def _query_upcoming_tasks(owner, *, limit: int):
    """该主体未完成且已排期的定时任务（next_run_at 升序）。"""
    from internal.entity.schedule_task_entity import ScheduleTaskStatus
    from internal.extension.database_extension import db
    from internal.model.schedule_task import ScheduleTask

    return (
        db.session.query(ScheduleTask)
        .filter(
            ScheduleTask.owner_type == "user",
            ScheduleTask.account_id == owner.owner_account_id,
            ScheduleTask.enabled.is_(True),
            ScheduleTask.next_run_at.isnot(None),
            ScheduleTask.status == ScheduleTaskStatus.ACTIVE.value,
        )
        .order_by(ScheduleTask.next_run_at.asc())
        .limit(limit)
        .all()
    )


def _render_task_line(task, *, tz) -> str:
    from internal.lib.relative_time import business_date_text, business_datetime_text

    name = _safe_text(getattr(task, "name", "") or getattr(task, "prompt", ""), 40)
    when = business_datetime_text(getattr(task, "next_run_at", None), tz=tz)
    if not name or not when:
        return ""
    recorded = business_date_text(getattr(task, "created_at", None), tz=tz)
    anchor = f"（记录于 {recorded}）" if recorded else ""
    return f"- 定时任务「{name}」：{when} 执行{anchor}"


def _query_recent_diaries(owner, *, cutoff: datetime, limit: int):
    """最近 ``DIARY_DAYS`` 天的日记（倒序）。"""
    from internal.extension.database_extension import db
    from sqlalchemy import text as _sql

    where, binds = owner.pg_sql_predicate("um")
    return db.session.execute(
        _sql(
            f"""SELECT um.content, um.created_at FROM user_memory um
                WHERE {where} AND um.status='active'
                  AND um.memory_type='diary'
                  AND um.created_at >= :cutoff
                ORDER BY um.created_at DESC
                LIMIT :n"""
        ),
        {**binds, "cutoff": cutoff, "n": limit},
    ).fetchall()


def _render_diary_line(row, *, tz) -> str:
    from internal.lib.relative_time import business_date_text

    content = _safe_text(row[0], 120)
    if not content:
        return ""
    recorded = business_date_text(row[1], tz=tz)
    return f"- 日记（记录于 {recorded or '日期未知'}）：{content}"


def build_source_trace(
    owner_key: str,
    *,
    topic_terms=(),
    now: datetime | None = None,
) -> str:
    """构造自我指涉查询的来源段；无数据或失败返回空串（绝不抛异常）。

    Args:
        owner_key: 记忆主体键（只对用户主体生效）。
        topic_terms: 当前查询的主题词（``MemoryRecallPlan.topic_terms``）。
            有主题词时**优先**只保留与主题相关的记录；一条都不相关则回退到
            最近记录（来源自证宁多勿漏）。
        now: 参考时间（测试注入）；默认当前时刻。
    """
    try:
        from internal.entity.memory_owner_entity import MemoryOwnerKey

        owner = MemoryOwnerKey.parse(owner_key)
    except Exception:
        logger.debug("来源追溯：主体键非法，跳过 owner=%r", owner_key, exc_info=True)
        return ""
    if owner.owner_account_id is None:
        return ""

    tz = None
    try:
        from internal.core.agent.business_time import business_now

        tz = business_now().tzinfo
    except Exception:
        logger.debug("来源追溯：业务时区解析失败，按 UTC 展示", exc_info=True)

    task_lines: list[str] = []
    try:
        tasks = _query_upcoming_tasks(owner, limit=UPCOMING_TASK_LIMIT)
        for task in tasks:
            line = _render_task_line(task, tz=tz)
            if line:
                task_lines.append(line)
    except Exception:
        logger.warning("来源追溯：定时任务查询失败（忽略）", exc_info=True)

    diary_lines: list[str] = []
    try:
        cutoff = _utc_naive(now) - timedelta(days=DIARY_DAYS)
        # 多取候选（输出仍截到 MAX_ITEMS）：主题过滤会把近几天无关流水剔掉，
        # 只取 5 条会让窗口内真正相关的记录排不进来。
        rows = _query_recent_diaries(owner, cutoff=cutoff, limit=MAX_ITEMS * 4)
        for row in rows:
            line = _render_diary_line(row, tz=tz)
            if line:
                diary_lines.append(line)
    except Exception:
        logger.warning("来源追溯：日记查询失败（忽略）", exc_info=True)

    lines = _select_lines(task_lines, diary_lines, topic_terms=topic_terms)
    if not lines:
        return ""
    return HEADER + "\n" + "\n".join(lines[:MAX_ITEMS])


def _select_lines(
    task_lines: list[str], diary_lines: list[str], *, topic_terms=()
) -> list[str]:
    """按主题相关性挑选条目（任务优先），并去重。

    相关性判定用「主题词是否出现在渲染后的行里」——任务名/日记内容都是
    用户自己说过的话，与查询同主题时字面重叠是最可靠的信号。没有一条相关时
    回退到最近记录：用户问「你从哪看到的」本身可能不带任何主题词。
    """
    terms = tuple(str(term).lower() for term in (topic_terms or ()) if str(term).strip())

    def _relevant(lines: list[str]) -> list[str]:
        if not terms:
            return list(lines)
        return [line for line in lines if any(term in line.lower() for term in terms)]

    if terms:
        matched_tasks = _relevant(task_lines)
        matched_diary = _relevant(diary_lines)
        if matched_tasks or matched_diary:
            task_lines, diary_lines = matched_tasks, matched_diary

    selected: list[str] = []
    seen: set[str] = set()
    for line in list(task_lines) + list(diary_lines):
        if line in seen:
            continue
        seen.add(line)
        selected.append(line)
        if len(selected) >= MAX_ITEMS:
            break
    return selected
