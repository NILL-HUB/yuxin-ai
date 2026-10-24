"""行为信号采集器（BehaviorSignalCollector）。

从既有表中读取**用户实际做过什么**，供巩固阶段归纳为行为偏好：
    - ``audit_log``（action='tool_invocation'）：工具使用频次与成败
    - ``tool_confirmation``：高风险动作的确认 / 拒绝
    - ``schedule_task_run``：自动任务的成功 / 失败 / 取消

设计约束：
    - 只读，不新增表——行为信号是既有业务表的投影，避免平行存储；
    - 只聚合，不做推断——「行为 → 偏好」的语义归纳在巩固阶段由 LLM 完成；
    - 不采集参数内容——审计载荷已脱敏，这里只取工具名与决策，降低隐私面。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Optional

from sqlalchemy import text

from internal.config.memory_settings import settings

logger = logging.getLogger(__name__)


@dataclass
class BehaviorSignalCollector:
    """把三类行为信号聚合成一个可归纳的结构化快照。"""

    database: Optional[object] = None
    config: Optional[object] = None

    def _get_db(self):
        if self.database is not None:
            return self.database
        from internal.extension.database_extension import db

        return db

    def _get_config(self):
        return self.config or settings.consolidation

    def collect(self, account_id: str, days: Optional[int] = None) -> Optional[dict]:
        """采集近 N 天行为信号；总量不足返回 None（不喂 LLM）。"""
        window_days = max(
            int(days or getattr(self._get_config(), "behavior_digest_days", 30) or 30), 1
        )
        min_signals = max(
            int(getattr(self._get_config(), "behavior_digest_min_signals", 10) or 10), 1
        )
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=window_days)
        params = {"account_id": account_id, "cutoff": cutoff}

        try:
            session = self._get_db().session
            tools = self._collect_tools(session, params)
            approvals = self._collect_approvals(session, params)
            task_runs = self._collect_task_runs(session, params)
            try:
                episodes = self._collect_episodes(session, params)
            except Exception:
                # 新表未迁移时不让整个行为摘要失效（其它三类信号仍然有效）
                logger.warning(
                    "BehaviorSignalCollector: task_episode 采集失败（迁移未执行？）",
                    exc_info=True,
                )
                episodes = {
                    "total": 0,
                    "by_outcome": {},
                    "by_attribution": {},
                    "tool_calls": 0,
                    "tool_failures": 0,
                    "tool_blocked": 0,
                }
        except Exception:
            logger.warning("BehaviorSignalCollector: 采集失败 account=%s", account_id, exc_info=True)
            return None

        total = (
            sum(item["count"] for item in tools)
            + approvals["confirmed"]
            + approvals["cancelled"]
            + sum(task_runs.values())
            + episodes["total"]
        )
        if total < min_signals:
            return None

        return {
            "window_days": window_days,
            "total_signals": total,
            "tools": tools,
            "approvals": approvals,
            "task_runs": task_runs,
            "episodes": episodes,
        }

    @staticmethod
    def _collect_tools(session, params: dict) -> list[dict]:
        rows = session.execute(
            text(
                """
                SELECT after_data->>'tool_name' AS tool_name,
                       after_data->>'decision' AS decision,
                       count(*) AS cnt
                FROM audit_log
                WHERE account_id = CAST(:account_id AS uuid)
                  AND action = 'tool_invocation'
                  AND created_at >= :cutoff
                GROUP BY 1, 2
                """
            ),
            params,
        ).fetchall()
        buckets: dict[str, dict] = {}
        for row in rows:
            name = str(row[0] or "").strip()
            if not name:
                continue
            item = buckets.setdefault(
                name,
                {"name": name, "count": 0, "success": 0, "failed": 0, "blocked": 0},
            )
            count = int(row[2] or 0)
            decision = str(row[1] or "")
            item["count"] += count
            # 口径：blocked/cancelled 是「未执行」，不属于工具失败；unknown 是审计
            # 缺失状态证据（历史数据/无进度帧），也不能虚报为失败——两者单列。
            if decision == "success":
                item["success"] += count
            elif decision in ("failed", "timeout", "interrupted", "error"):
                item["failed"] += count
            elif decision in ("blocked", "cancelled"):
                item["blocked"] += count
        return sorted(buckets.values(), key=lambda x: x["count"], reverse=True)[:15]

    @staticmethod
    def _collect_episodes(session, params: dict) -> dict:
        """任务结果分布（task_episode）：同类任务解决率与失败归因的运行时读取点。"""
        rows = session.execute(
            text(
                """
                SELECT outcome,
                       attribution,
                       count(*) AS cnt,
                       COALESCE(SUM(tool_calls), 0) AS tool_calls,
                       COALESCE(SUM(tool_failures), 0) AS tool_failures,
                       COALESCE(SUM(tool_blocked), 0) AS tool_blocked
                FROM task_episode
                WHERE account_id = CAST(:account_id AS uuid)
                  AND created_at >= :cutoff
                GROUP BY 1, 2
                """
            ),
            params,
        ).fetchall()
        by_outcome: dict[str, int] = {}
        by_attribution: dict[str, int] = {}
        total = 0
        tool_calls = tool_failures = tool_blocked = 0
        for row in rows:
            outcome, attribution, cnt, calls, failures, blocked = row
            count = int(cnt or 0)
            total += count
            outcome_key = str(outcome or "unknown")
            by_outcome[outcome_key] = by_outcome.get(outcome_key, 0) + count
            attribution_key = str(attribution or "").strip()
            if attribution_key:
                by_attribution[attribution_key] = by_attribution.get(attribution_key, 0) + count
            tool_calls += int(calls or 0)
            tool_failures += int(failures or 0)
            tool_blocked += int(blocked or 0)
        return {
            "total": total,
            "by_outcome": by_outcome,
            "by_attribution": by_attribution,
            "tool_calls": tool_calls,
            "tool_failures": tool_failures,
            "tool_blocked": tool_blocked,
        }

    @staticmethod
    def _collect_approvals(session, params: dict) -> dict:
        rows = session.execute(
            text(
                """
                SELECT tool_name, status, count(*) AS cnt
                FROM tool_confirmation
                WHERE owner_account_id = CAST(:account_id AS uuid)
                  AND created_at >= :cutoff
                GROUP BY 1, 2
                """
            ),
            params,
        ).fetchall()
        result = {"confirmed": 0, "cancelled": 0, "by_tool": []}
        for tool_name, status, cnt in rows:
            count = int(cnt or 0)
            if status == "confirmed":
                result["confirmed"] += count
                result["by_tool"].append({"name": tool_name, "decision": "confirmed", "count": count})
            elif status in ("cancelled", "expired"):
                result["cancelled"] += count
                result["by_tool"].append({"name": tool_name, "decision": "cancelled", "count": count})
        result["by_tool"] = sorted(result["by_tool"], key=lambda x: x["count"], reverse=True)[:10]
        return result

    @staticmethod
    def _collect_task_runs(session, params: dict) -> dict:
        rows = session.execute(
            text(
                """
                SELECT status, count(*) AS cnt
                FROM schedule_task_run
                WHERE account_id = CAST(:account_id AS uuid)
                  AND started_at >= :cutoff
                GROUP BY 1
                """
            ),
            params,
        ).fetchall()
        return {str(status or "unknown"): int(cnt or 0) for status, cnt in rows}
