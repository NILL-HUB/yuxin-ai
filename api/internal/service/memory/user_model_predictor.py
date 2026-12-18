"""用户模型预测（先验）：从记忆 + 当前状态推断「用户此刻/下一步可能要什么」。

## 这是什么 / 不是什么

- **是**：把「长期记忆画像 + 近 7 天流水 + 进行中工作项(work_item) + 活跃目标
  (user_goal) + 近期日程(schedule_task) + 最近对话(message) + 历史反馈 +
  本地时间」压成 ≤3 个候选项（提醒/建议排程/建议购买/建议看看/状态检查/
  继续跟进），每个候选**必须带真实证据 id**（记忆 id 或上下文信号 id），
  置信度 < 0.6 一律不给——宁可不说，也不猜错。
- **不是**：不生成最终文案（由表达层/Agent 生成）、不做跨用户学习、不写任何记忆。

## 2026-12-19 成熟化（相对旧版只读影子）

旧版仅输入「20 条画像/近期记忆 + UTC 时间」，真实回放 top1 8.3% / top3 41.7%：
预测不到「用户正在做的事 / 即将到期的日程 / 刚刚聊到的主题 / 用户已经否决过的
建议」。现在补齐：
1. **上下文信号**：work_item 进行中任务、user_goal 活跃目标、schedule_task 未来
   7 天日程、最近 3 天对话、用户本地时区时间；
2. **反馈闭环**：读取 proactive_feed（kind=user_model_suggestion）的历史反馈：
   ``mute_kind`` → 30 天内完全静默；某 action_type 的 ``not_useful`` → 抑制该类；
   连续 dismiss → 抑制该类；拦截结果同时告知模型，避免重复给已被否决的建议；
3. **动作类型**扩为 6 类（新增 ``follow_up`` 跟进未完成任务）；
4. **证据 id 空间**：记忆 id 原样；上下文用 ``work:<uuid> / goal:<uuid> /
   schedule:<uuid> / recent:<uuid>`` 前缀，仍做真实 id 校验，防模型编造理由；
5. 生产接线由 ``internal/task/proactive_user_model_tasks.py`` 接入
   ``ProactiveEventService.ingest()``：受用户主动性档位/每日预算/静默时段/
   反馈抑制约束，不再永久只写影子；低置信候选仍按影子留存审计。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

# 动作类型（粗粒度、可执行；新增 follow_up 覆盖「继续跟进未完成任务/项目」）
ACTION_REMIND = "remind"
ACTION_SUGGEST_SCHEDULE = "suggest_schedule"
ACTION_SUGGEST_PURCHASE = "suggest_purchase"
ACTION_SUGGEST_CONTENT = "suggest_content"
ACTION_CHECK_STATUS = "check_status"
ACTION_FOLLOW_UP = "follow_up"
ACTION_TYPES = frozenset(
    {
        ACTION_REMIND,
        ACTION_SUGGEST_SCHEDULE,
        ACTION_SUGGEST_PURCHASE,
        ACTION_SUGGEST_CONTENT,
        ACTION_CHECK_STATUS,
        ACTION_FOLLOW_UP,
    }
)

# 置信度门控：低于此值不输出（防呆：猜测不作为建议展示）
MIN_CONFIDENCE = 0.6


@dataclass(frozen=True)
class PredictedNeed:
    """一个预测候选（不可变，便于审计与快照对比）。"""

    action_type: str
    label: str
    confidence: float
    evidence: tuple[str, ...]
    reason: str = ""


def sanitize_predictions(
    raw: Any,
    *,
    valid_memory_ids: Iterable[str],
    limit: int = 3,
    min_confidence: float = MIN_CONFIDENCE,
) -> list[PredictedNeed]:
    """把 LLM 输出清洗成**可安全使用**的候选列表（纯函数，可单测）。

    四条硬约束（任一不满足即丢弃该候选，不做「修补」）：
    1. `action_type` 必须是已登记的粗粒度类型（不允许模型自造）；
    2. `confidence` 必须是数字且 ≥ `min_confidence`；
    3. `evidence` 非空，且**每个 id 都必须真实出现在本轮输入里**
       （记忆 id 或 ``work:/goal:/schedule:/recent:`` 上下文 id；否则视为编造证据）；
    4. `label` 非空且 ≤40 字（防止注入整段文案）。

    为什么证据必须校验：预测的价值是「能说出因为你说过 X」。
    证据 id 不在库里，说明模型在编理由，这类候选一旦展示就是误导。
    """
    if not isinstance(raw, list):
        return []
    valid = {str(x) for x in valid_memory_ids}
    out: list[PredictedNeed] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        action_type = str(item.get("action_type") or "").strip()
        if action_type not in ACTION_TYPES or action_type in seen:
            continue
        label = str(item.get("label") or "").strip()
        if not label or len(label) > 40:
            continue
        try:
            confidence = float(item.get("confidence"))
        except (TypeError, ValueError):
            continue
        if confidence < float(min_confidence) or confidence > 1.0:
            continue
        raw_evidence = item.get("evidence")
        if not isinstance(raw_evidence, (list, tuple)):
            continue
        # 模型常把 id 包成 "[m1]" / "（m1）" / "m1," —— 统一剥掉包装再校验，
        # 否则「格式差异」会被误判成「编造证据」，把好候选整条丢掉（实测返回 0 条）。
        evidence = tuple(
            cleaned
            for cleaned in (
                str(x).strip().strip("[]（）()「」,，.。'\"") for x in raw_evidence
            )
            if cleaned
        )
        if not evidence or any(e not in valid for e in evidence):
            continue
        seen.add(action_type)
        reason = str(item.get("reason") or "").strip()[:60]
        out.append(
            PredictedNeed(
                action_type=action_type,
                label=label,
                confidence=round(confidence, 3),
                evidence=evidence[:5],
                reason=reason,
            )
        )
        if len(out) >= max(int(limit), 1):
            break
    return out


def parse_predictions(raw_text: str) -> Any:
    """从模型输出里抠出 JSON 数组（容忍 ```json 围栏与前后废话）。"""
    text = str(raw_text or "").strip()
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except Exception:
        return None


def summarize_feedback(rows: Iterable[Any]) -> dict:
    """把历史反馈行聚合为 ``{suppress_all, suppressed_action_types, notes}``。

    纯函数（rows 是 3 元组 ``(action_type, feedback, status)``），便于单测：
    - ``mute_kind``：用户明确说不要再被这类主动动态打扰 → 全量抑制；
    - 同一 action_type 出现过 ``not_useful`` → 抑制该类型；
    - 同一 action_type 被 dismiss ≥2 次 → 抑制该类型（一次误触只当轻微信号）。
    """
    not_useful: dict[str, int] = {}
    dismissed: dict[str, int] = {}
    useful: dict[str, int] = {}
    notes: list[str] = []
    suppress_all = False
    for action_type, feedback, status in rows:
        action = str(action_type or "").strip()
        fb = str(feedback or "").strip().lower()
        st = str(status or "").strip().lower()
        if fb == "mute_kind":
            suppress_all = True
            notes.append("user muted kind")
            continue
        if not action:
            continue
        if fb == "not_useful":
            not_useful[action] = not_useful.get(action, 0) + 1
            notes.append(f"{action}:not_useful")
        elif fb == "useful":
            useful[action] = useful.get(action, 0) + 1
            notes.append(f"{action}:useful")
        elif st == "dismissed" and not fb:
            dismissed[action] = dismissed.get(action, 0) + 1
            notes.append(f"{action}:dismissed")
    suppressed = {
        action
        for action, count in not_useful.items()
        if count >= 1
    } | {
        action
        for action, count in dismissed.items()
        if count >= 2
    }
    # 有用反馈不能抵消显式否决（安全优先）
    return {
        "suppress_all": suppress_all,
        "suppressed_action_types": suppressed,
        "not_useful": not_useful,
        "dismissed": dismissed,
        "useful": useful,
        "notes": notes[-10:],
    }


class UserModelPredictor:
    """把记忆与当前状态压成「下一步可能要什么」的先验（只读，不写任何数据）。"""

    #: 近 N 天的流水参与预测（更早的由主题聚合压缩成阶段事实，粒度已够）
    RECENT_DAYS = 7
    #: 画像类记忆最多取多少条作为信号
    MAX_PROFILE_SIGNALS = 30
    #: 进行中工作项 / 未来日程 / 活跃目标 / 最近对话的上限
    MAX_WORK_ITEMS = 5
    MAX_SCHEDULES = 5
    MAX_GOALS = 4
    MAX_RECENT_TURNS = 6
    RECENT_TURN_DAYS = 3
    FEEDBACK_WINDOW_DAYS = 30
    SCHEDULE_LOOKAHEAD_DAYS = 7

    def __init__(self, db=None, llm=None) -> None:
        self._db = db
        self._llm = llm

    # ------------------------------------------------------------------
    def predict(
        self,
        owner_key: str,
        *,
        now: Optional[Any] = None,
        limit: int = 3,
        as_of: Optional[Any] = None,
    ) -> list[PredictedNeed]:
        """返回 ≤`limit` 个候选；任何环节失败都返回空列表（绝不抛给调用方）。

        Args:
            as_of: **历史时刻快照**（严谨离线回放用）。非空时只读
                ``created_at/updated_at <= as_of`` 的记忆与上下文信号，
                模拟「当时的状态」——否则会泄漏未来信息，指标虚高。
        """
        try:
            signals = self._collect_signals(owner_key, now=now, as_of=as_of)
        except Exception:
            logger.warning("user_model_predict: 收集信号失败", exc_info=True)
            return []
        if signals.get("suppress_all"):
            logger.info("user_model_predict: 用户已静音此类建议，跳过预测")
            return []
        if not signals.get("ids"):
            return []

        raw = self._ask_llm(signals)
        preds = sanitize_predictions(raw, valid_memory_ids=signals["ids"], limit=limit)
        suppressed = set(signals.get("suppressed_action_types") or ())
        if suppressed:
            preds = [p for p in preds if p.action_type not in suppressed]
        return preds[: max(int(limit), 1)]

    # ------------------------------------------------------------------
    def _collect_signals(
        self,
        owner_key: str,
        *,
        now: Optional[Any] = None,
        as_of: Optional[Any] = None,
    ) -> dict:
        """收集记忆 + 当前任务/目标/日程/对话/反馈/本地时间信号（全部只读）。"""
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db as _db
        from sqlalchemy import text as _sql

        db = self._db or _db
        owner = MemoryOwnerKey.parse(owner_key)
        current = now or datetime.now(UTC)
        cutoff = as_of or current
        cutoff_naive = self._naive_utc(cutoff)
        account_id = (
            str(owner.owner_account_id) if owner.owner_account_id is not None else ""
        )
        tz_name = self._resolve_timezone(db, account_id)
        local_dt = self._local_datetime(current, tz_name)

        memories = self._load_memories(db, owner, cutoff_naive)
        signals: dict[str, Any] = {
            "memories": memories,
            "work_items": [],
            "schedules": [],
            "goals": [],
            "recent_turns": [],
            "feedback": {"suppress_all": False, "suppressed_action_types": set(), "notes": []},
            "local_time": local_dt.strftime("%Y-%m-%d %H:%M"),
            "weekday": "星期" + "一二三四五六日"[local_dt.weekday()],
            "hour": local_dt.hour,
            "timezone": tz_name,
            "ids": [m["id"] for m in memories],
        }

        if account_id:
            work_items = self._safe_load(
                self._load_work_items, db, account_id, cutoff_naive, as_of is not None, []
            )
            schedules = self._safe_load(
                self._load_schedules, db, account_id, cutoff_naive, as_of is not None, []
            )
            goals = self._safe_load(
                self._load_goals, db, account_id, cutoff_naive, as_of is not None, []
            )
            recent = self._safe_load(
                self._load_recent_turns, db, account_id, cutoff_naive, []
            )
            feedback = self._safe_load(
                self._load_feedback, db, account_id, cutoff_naive,
                {"suppress_all": False, "suppressed_action_types": set(), "notes": []},
            )
            signals.update(
                {
                    "work_items": work_items,
                    "schedules": schedules,
                    "goals": goals,
                    "recent_turns": recent,
                    "feedback": feedback,
                    "suppress_all": bool(feedback.get("suppress_all")),
                    "suppressed_action_types": set(
                        feedback.get("suppressed_action_types") or ()
                    ),
                }
            )
            for item in [*work_items, *schedules, *goals, *recent]:
                sid = str(item.get("id") or "")
                if sid:
                    signals["ids"].append(sid)
        return signals

    @staticmethod
    def _safe_load(fn, *args):
        try:
            return fn(*args)
        except Exception:
            logger.warning("user_model_predict: 信号加载失败 fn=%s", fn.__name__, exc_info=True)
            return args[-1] if args and isinstance(args[-1], (list, dict)) else []

    @staticmethod
    def _naive_utc(value) -> datetime:
        from datetime import UTC as _UTC

        if value is None:
            return datetime.now(_UTC).replace(tzinfo=None)
        if value.tzinfo is not None:
            return value.astimezone(_UTC).replace(tzinfo=None)
        return value

    @staticmethod
    def _resolve_timezone(db, account_id: str) -> str:
        if not account_id:
            return "Asia/Shanghai"
        try:
            from sqlalchemy import text as _sql

            row = db.session.execute(
                _sql("SELECT timezone FROM account_setting WHERE account_id = CAST(:a AS uuid) LIMIT 1"),
                {"a": account_id},
            ).fetchone()
            return str(row[0]) if row and row[0] else "Asia/Shanghai"
        except Exception:
            return "Asia/Shanghai"

    @staticmethod
    def _local_datetime(value, tz_name: str) -> datetime:
        from zoneinfo import ZoneInfo

        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = ZoneInfo("Asia/Shanghai")
        aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return aware.astimezone(tz)

    @staticmethod
    def _load_memories(db, owner, cutoff_naive: datetime) -> list[dict]:
        from sqlalchemy import text as _sql

        where, binds = owner.pg_sql_predicate("um")
        rows = db.session.execute(
            _sql(
                f"""SELECT um.id::text, um.content, um.memory_type, um.created_at,
                           coalesce(um.metadata->>'memory_point','') AS point
                    FROM user_memory um
                    WHERE {where}
                      AND um.status = 'active'
                      AND um.created_at <= :cutoff
                      AND (um.memory_type IN
                             ('preference','habit','identity','goal','capability','aversion',
                              'health','relationship','constraint')
                           OR um.created_at >= :since)
                    ORDER BY (um.metadata->>'salience_score')::float8 DESC NULLS LAST,
                             um.created_at DESC
                    LIMIT :limit"""
            ),
            {
                **binds,
                "cutoff": cutoff_naive,
                "since": cutoff_naive - timedelta(days=UserModelPredictor.RECENT_DAYS),
                "limit": UserModelPredictor.MAX_PROFILE_SIGNALS,
            },
        ).fetchall()
        return [
            {
                "id": str(r[0]),
                "content": str(r[1] or ""),
                "memory_type": str(r[2] or ""),
                "point": str(r[4] or ""),
            }
            for r in rows
            if str(r[1] or "").strip()
        ]

    @staticmethod
    def _load_work_items(
        db, account_id: str, cutoff_naive: datetime, historical: bool, default: list
    ) -> list[dict]:
        from sqlalchemy import text as _sql

        rows = db.session.execute(
            _sql(
                """SELECT id::text, kind, title, summary, state, state_reason, updated_at
                   FROM work_item
                   WHERE owner_account_id = CAST(:a AS uuid)
                     AND state IN ('queued','running','idle','waiting_person','review','blocked')
                     AND created_at <= :cutoff
                   ORDER BY updated_at DESC
                   LIMIT :limit"""
            ),
            {"a": account_id, "cutoff": cutoff_naive, "limit": UserModelPredictor.MAX_WORK_ITEMS},
        ).fetchall()
        out = []
        for r in rows:
            updated = r[6]
            if historical and updated is not None and updated > cutoff_naive:
                continue
            out.append({
                "id": f"work:{r[0]}",
                "kind": str(r[1] or ""),
                "title": str(r[2] or "")[:160],
                "summary": str(r[3] or "")[:200],
                "state": str(r[4] or ""),
                "state_reason": str(r[5] or "")[:120],
                "updated_at": updated,
            })
        return out

    @staticmethod
    def _load_schedules(
        db, account_id: str, cutoff_naive: datetime, historical: bool, default: list
    ) -> list[dict]:
        from sqlalchemy import text as _sql

        lo = cutoff_naive - timedelta(hours=2)
        hi = cutoff_naive + timedelta(days=UserModelPredictor.SCHEDULE_LOOKAHEAD_DAYS)
        rows = db.session.execute(
            _sql(
                """SELECT id::text, name, cron_humanized, next_run_at, updated_at
                   FROM schedule_task
                   WHERE account_id = CAST(:a AS uuid) AND owner_type = 'user'
                     AND enabled = true AND status = 'active'
                     AND created_at <= :cutoff
                     AND next_run_at IS NOT NULL
                     AND next_run_at >= :lo AND next_run_at <= :hi
                   ORDER BY next_run_at ASC
                   LIMIT :limit"""
            ),
            {
                "a": account_id, "cutoff": cutoff_naive, "lo": lo, "hi": hi,
                "limit": UserModelPredictor.MAX_SCHEDULES,
            },
        ).fetchall()
        out = []
        for r in rows:
            updated = r[4]
            if historical and updated is not None and updated > cutoff_naive:
                continue
            out.append({
                "id": f"schedule:{r[0]}",
                "name": str(r[1] or "")[:120],
                "cron_humanized": str(r[2] or "")[:120],
                "next_run_at": r[3],
            })
        return out

    @staticmethod
    def _load_goals(
        db, account_id: str, cutoff_naive: datetime, historical: bool, default: list
    ) -> list[dict]:
        from sqlalchemy import text as _sql

        rows = db.session.execute(
            _sql(
                """SELECT id::text, title, description, target_date, last_progress_at,
                          updated_at, created_at
                   FROM user_goal
                   WHERE account_id = CAST(:a AS uuid) AND status = 'active'
                     AND created_at <= :cutoff
                   ORDER BY updated_at DESC
                   LIMIT :limit"""
            ),
            {"a": account_id, "cutoff": cutoff_naive, "limit": UserModelPredictor.MAX_GOALS},
        ).fetchall()
        out = []
        for r in rows:
            if historical and r[5] is not None and r[5] > cutoff_naive:
                continue
            last_progress = r[4] or r[6]
            stale_days = (
                max((cutoff_naive.date() - last_progress.date()).days, 0)
                if last_progress else None
            )
            out.append({
                "id": f"goal:{r[0]}",
                "title": str(r[1] or "")[:160],
                "description": str(r[2] or "")[:160],
                "target_date": str(r[3]) if r[3] else "",
                "stale_days": stale_days,
            })
        return out

    @staticmethod
    def _load_recent_turns(db, account_id: str, cutoff_naive: datetime, default: list) -> list[dict]:
        from sqlalchemy import text as _sql

        since = cutoff_naive - timedelta(days=UserModelPredictor.RECENT_TURN_DAYS)
        rows = db.session.execute(
            _sql(
                """SELECT id::text, query, answer, created_at, coalesce(invoke_from,'')
                   FROM message
                   WHERE created_by = CAST(:a AS uuid)
                     AND created_at <= :cutoff AND created_at >= :since
                     AND coalesce(query,'') <> ''
                     AND coalesce(invoke_from,'') <> 'schedule'
                   ORDER BY created_at DESC
                   LIMIT :limit"""
            ),
            {
                "a": account_id, "cutoff": cutoff_naive, "since": since,
                "limit": UserModelPredictor.MAX_RECENT_TURNS,
            },
        ).fetchall()
        out = []
        for r in reversed(rows):
            query = str(r[1] or "").strip()
            if not query or query.startswith("现在是定时任务"):
                continue
            out.append({
                "id": f"recent:{r[0]}",
                "query": query[:160],
                "answer": str(r[2] or "")[:120],
                "created_at": r[3],
            })
        return out

    @staticmethod
    def _load_feedback(db, account_id: str, cutoff_naive: datetime, default: dict) -> dict:
        from sqlalchemy import text as _sql

        since = cutoff_naive - timedelta(days=UserModelPredictor.FEEDBACK_WINDOW_DAYS)
        rows = db.session.execute(
            _sql(
                """SELECT payload->>'action_type', feedback, status
                   FROM proactive_feed
                   WHERE owner_account_id = CAST(:a AS uuid)
                     AND kind = 'user_model_suggestion'
                     AND created_at <= :cutoff AND created_at >= :since
                     AND (feedback IS NOT NULL OR status = 'dismissed')
                   ORDER BY created_at DESC
                   LIMIT 80"""
            ),
            {"a": account_id, "cutoff": cutoff_naive, "since": since},
        ).fetchall()
        return summarize_feedback((r[0], r[1], r[2]) for r in rows)

    # ------------------------------------------------------------------
    @staticmethod
    def _render_context(signals: dict) -> tuple[str, str]:
        """渲染非记忆上下文与反馈文本（拼装与测试复用同一实现）。"""
        sections: list[str] = []

        def _fmt_ts(value) -> str:
            if isinstance(value, datetime):
                return value.strftime("%Y-%m-%d %H:%M")
            return str(value or "")

        work_lines = []
        for item in signals.get("work_items") or []:
            detail = item.get("summary") or item.get("state_reason") or ""
            work_lines.append(
                f"[{item['id']}] ({item.get('state')}·{item.get('kind')}) "
                f"{item.get('title')}" + (f"：{detail}" if detail else "")
            )
        sections.append("进行中工作项（id 可引用为证据）：\n" + ("\n".join(work_lines) or "（无）"))

        sched_lines = []
        for item in signals.get("schedules") or []:
            when = _fmt_ts(item.get("next_run_at"))
            sched_lines.append(
                f"[{item['id']}] {item.get('name')}"
                + (f"（{item.get('cron_humanized')}）" if item.get("cron_humanized") else "")
                + (f"，下次 {when}" if when else "")
            )
        sections.append("近期日程（id 可引用为证据）：\n" + ("\n".join(sched_lines) or "（无）"))

        goal_lines = []
        for item in signals.get("goals") or []:
            suffix = []
            if item.get("target_date"):
                suffix.append(f"目标日期 {item['target_date']}")
            if item.get("stale_days") is not None:
                suffix.append(f"{item['stale_days']} 天未推进")
            detail = item.get("description") or ""
            goal_lines.append(
                f"[{item['id']}] {item.get('title')}"
                + (f"（{'；'.join(suffix)}）" if suffix else "")
                + (f"：{detail}" if detail else "")
            )
        sections.append("活跃长期目标（id 可引用为证据）：\n" + ("\n".join(goal_lines) or "（无）"))

        recent_lines = []
        for item in signals.get("recent_turns") or []:
            recent_lines.append(
                f"[{item['id']}] 用户：{item.get('query')}"
                + (f"；助手：{item.get('answer')}" if item.get("answer") else "")
            )
        sections.append("最近对话（近 3 天，id 可引用为证据）：\n" + ("\n".join(recent_lines) or "（无）"))

        feedback = signals.get("feedback") or {}
        fb_lines = [str(note) for note in (feedback.get("notes") or [])]
        if feedback.get("suppressed_action_types"):
            fb_lines.append(
                "已否决动作类型（禁止再推荐）："
                + "、".join(sorted(feedback["suppressed_action_types"]))
            )
        sections.append("历史反馈（避免重复打扰）：\n" + ("\n".join(fb_lines) or "（无）"))
        return "\n\n".join(sections), "\n".join(fb_lines) or "（无）"

    # ------------------------------------------------------------------
    def _ask_llm(self, signals: dict) -> Any:
        """调模型产出候选（prompt 走提示词库，不硬编码）。"""
        try:
            from internal.service.language_model_service import LanguageModelService
            from internal.service.memory.llm_activity_probe import LLMActivityProbe
            from internal.service.system_prompt_library_service import SystemPromptLibraryService

            body = "\n".join(
                f"[{m['id']}] ({m['memory_type']}) "
                + (str(m["content"] or "")[:220]).replace("\n", " ")
                + (f"（要点：{m['point']}）" if m.get("point") else "")
                for m in signals["memories"]
            )
            context_text, feedback_text = self._render_context(signals)
            prompt = SystemPromptLibraryService().get_prompt_or_default(
                "memory_user_model_predict_prompt"
            ).format(
                memories=body or "（无）",
                context=context_text,
                feedback=feedback_text,
                local_time=signals["local_time"],
                weekday=signals["weekday"],
                hour=signals["hour"],
                timezone=signals.get("timezone", "Asia/Shanghai"),
            )
            llm = self._llm or LanguageModelService.get_feature_model(
                "memory_consolidation"
            )
            result = LLMActivityProbe.invoke_with_probe(
                llm, prompt, feature_key="memory_consolidation"
            )
            return parse_predictions(str(getattr(result, "content", "") or ""))
        except Exception:
            logger.warning("user_model_predict: 模型调用失败（返回空预测）", exc_info=True)
            return None
