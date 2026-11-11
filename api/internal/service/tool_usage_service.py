"""工具级调用统计（排序权重 / 淘汰判定 / 自动审批证据的唯一数据源）。

写入：`rollup_day()` 从 `audit_log(action='tool_invocation')` 按天聚合。
读取：`load_stats()` 供 `ToolCandidateCollector` 回填候选 metadata，
      以及淘汰扫描、自动审批规则引擎使用。

设计约束：
- 只统计，不落用户输入输出；
- 聚合幂等（同一天重复跑覆盖而不是累加）；
- 无样本时不伪造成功率：`success_rate=0` 且不覆盖健康状态。
"""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Integer, case, cast, func
from sqlalchemy.dialects.postgresql import insert as pg_insert

from internal.extension.database_extension import db
from internal.model import AuditLog, ToolUsageDaily

logger = logging.getLogger(__name__)

# 归为失败的状态词（AgentThought.status / ToolInvocationAuditService.status）
_FAILURE_STATUS_FRAGMENTS = ("error", "fail", "timeout", "cancel", "blocked")
_SUCCESS_STATUS_VALUES = {"success", "succeeded", "ok", "completed", "resolved"}


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ToolUsageService:
    def __init__(self, session=None):
        self.session = session or db.session

    # ------------------------------------------------------------------ 写入

    def rollup_day(self, stat_date: date) -> dict[str, Any]:
        """聚合某一天的工具调用（幂等：同日重复执行覆盖）。"""
        start = datetime.combine(stat_date, datetime.min.time())
        end = start + timedelta(days=1)
        tool_id_expr = AuditLog.after_data["tool_id"].astext
        status_expr = func.lower(func.coalesce(AuditLog.after_data["status"].astext, ""))
        failure_expr = AuditLog.after_data["failure_reason"].astext

        success_condition = status_expr.in_(sorted(_SUCCESS_STATUS_VALUES))
        failure_condition = status_expr.like("%error%") | status_expr.like("%fail%")

        rows = (
            self.session.query(
                tool_id_expr.label("tool_id"),
                func.max(AuditLog.after_data["source_type"].astext).label("source_type"),
                func.max(AuditLog.after_data["runtime_name"].astext).label("runtime_name"),
                func.count().label("call_count"),
                func.sum(case((success_condition, 1), else_=0)).label("success_count"),
                func.sum(case((failure_condition, 1), else_=0)).label("failure_count"),
                func.avg(cast(AuditLog.after_data["latency_ms"].astext, Integer)).label("avg_latency_ms"),
                func.max(cast(AuditLog.after_data["latency_ms"].astext, Integer)).label("max_latency_ms"),
                func.count(func.distinct(AuditLog.account_id)).label("distinct_accounts"),
                func.max(AuditLog.created_at).label("last_called_at"),
                func.max(failure_expr).label("last_failure_reason"),
            )
            .filter(
                AuditLog.action == "tool_invocation",
                AuditLog.created_at >= start,
                AuditLog.created_at < end,
                tool_id_expr.isnot(None),
                tool_id_expr != "",
            )
            .group_by(tool_id_expr)
            .all()
        )

        written = 0
        for row in rows:
            tool_id = str(row.tool_id or "").strip()
            if not tool_id:
                continue
            # status 存在但从未出现 success 词、且无 failure 词时，按成功计（历史数据常态）
            classified = int(row.success_count or 0) + int(row.failure_count or 0)
            success_count = int(row.success_count or 0)
            failure_count = int(row.failure_count or 0)
            call_count = int(row.call_count or 0)
            if classified == 0:
                success_count = call_count
            else:
                # 未命中任何词的调用按成功处理（保持 success+failure=call 的预算）
                success_count = max(call_count - failure_count, success_count)

            values = {
                "tool_id": tool_id,
                "source_type": str(row.source_type or ""),
                "tool_name": _tool_name_from_tool_id(tool_id),
                "runtime_name": str(row.runtime_name or ""),
                "stat_date": stat_date,
                "call_count": call_count,
                "success_count": success_count,
                "failure_count": failure_count,
                "blocked_count": 0,
                "avg_latency_ms": int(row.avg_latency_ms or 0),
                "max_latency_ms": int(row.max_latency_ms or 0),
                "distinct_accounts": int(row.distinct_accounts or 0),
                "last_called_at": row.last_called_at,
            }
            statement = pg_insert(ToolUsageDaily).values(**values)
            statement = statement.on_conflict_do_update(
                constraint="uq_tool_usage_daily_tool_date",
                set_={
                    "source_type": statement.excluded.source_type,
                    "tool_name": statement.excluded.tool_name,
                    "runtime_name": statement.excluded.runtime_name,
                    "call_count": statement.excluded.call_count,
                    "success_count": statement.excluded.success_count,
                    "failure_count": statement.excluded.failure_count,
                    "avg_latency_ms": statement.excluded.avg_latency_ms,
                    "max_latency_ms": statement.excluded.max_latency_ms,
                    "distinct_accounts": statement.excluded.distinct_accounts,
                    "last_called_at": statement.excluded.last_called_at,
                    "updated_at": _utcnow_naive(),
                },
            )
            self.session.execute(statement)
            written += 1
        self.session.commit()
        logger.info("tool_usage rollup date=%s tools=%s", stat_date, written)
        return {"stat_date": stat_date.isoformat(), "tool_count": written}

    def rollup_recent(self, days: int = 2) -> dict[str, Any]:
        """补跑最近 N 天（定时任务默认跑昨天与今天，避免跨日边界丢数据）。"""
        today = _utcnow_naive().date()
        results = []
        for offset in range(max(int(days), 1)):
            results.append(self.rollup_day(today - timedelta(days=offset)))
        return {"days": days, "results": results}

    # ------------------------------------------------------------------ 读取

    def load_stats(
        self,
        tool_ids: list[str],
        *,
        days: int = 30,
    ) -> dict[str, dict[str, Any]]:
        """批量读取最近 N 天统计，返回 {tool_id: {success_rate, avg_latency, ...}}。"""
        ids = [str(item) for item in tool_ids if item]
        if not ids:
            return {}
        since = _utcnow_naive().date() - timedelta(days=max(int(days), 1))
        rows = (
            self.session.query(
                ToolUsageDaily.tool_id.label("tool_id"),
                func.sum(ToolUsageDaily.call_count).label("call_count"),
                func.sum(ToolUsageDaily.success_count).label("success_count"),
                func.sum(ToolUsageDaily.failure_count).label("failure_count"),
                func.sum(ToolUsageDaily.avg_latency_ms * ToolUsageDaily.call_count).label("latency_weighted"),
                func.max(ToolUsageDaily.last_called_at).label("last_called_at"),
            )
            .filter(
                ToolUsageDaily.tool_id.in_(ids),
                ToolUsageDaily.stat_date >= since,
            )
            .group_by(ToolUsageDaily.tool_id)
            .all()
        )
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            call_count = int(row.call_count or 0)
            success_count = int(row.success_count or 0)
            failure_count = int(row.failure_count or 0)
            sample = success_count + failure_count
            success_rate = round(success_count / sample, 4) if sample else 0.0
            avg_latency = (
                int(float(row.latency_weighted or 0) / call_count) if call_count else 0
            )
            result[str(row.tool_id)] = {
                "call_count": call_count,
                "success_count": success_count,
                "failure_count": failure_count,
                "success_rate": success_rate,
                "avg_latency": avg_latency,
                "last_called_at": row.last_called_at,
                "health_status": self._health_status(call_count, failure_count),
            }
        return result

    def tool_summary(self, tool_id: str, *, days: int = 30) -> dict[str, Any]:
        return self.load_stats([tool_id], days=days).get(
            str(tool_id),
            {
                "call_count": 0,
                "success_count": 0,
                "failure_count": 0,
                "success_rate": 0.0,
                "avg_latency": 0,
                "last_called_at": None,
                "health_status": "healthy",
            },
        )

    def summary_for_prefix(self, prefix: str, *, days: int = 30) -> dict[str, Any]:
        """按 tool_id 前缀聚合（provider 级工具的观察期判定用）。

        MCP 安装是 provider 粒度（`mcp:{provider_id}`），而真实调用统计是工具粒度
        （`mcp:{provider_id}:{tool_name}`）；不按前缀聚合会让观察期永远读不到数据。
        """
        prefix = str(prefix or "")
        if not prefix:
            return self.tool_summary("", days=days)
        since = _utcnow_naive().date() - timedelta(days=max(int(days), 1))
        row = (
            self.session.query(
                func.sum(ToolUsageDaily.call_count).label("call_count"),
                func.sum(ToolUsageDaily.success_count).label("success_count"),
                func.sum(ToolUsageDaily.failure_count).label("failure_count"),
                func.sum(ToolUsageDaily.avg_latency_ms * ToolUsageDaily.call_count).label("latency_weighted"),
                func.max(ToolUsageDaily.last_called_at).label("last_called_at"),
            )
            .filter(
                ToolUsageDaily.tool_id.like(f"{prefix}%"),
                ToolUsageDaily.stat_date >= since,
            )
            .one()
        )
        call_count = int(row.call_count or 0)
        success_count = int(row.success_count or 0)
        failure_count = int(row.failure_count or 0)
        sample = success_count + failure_count
        return {
            "call_count": call_count,
            "success_count": success_count,
            "failure_count": failure_count,
            "success_rate": round(success_count / sample, 4) if sample else 0.0,
            "avg_latency": int(float(row.latency_weighted or 0) / call_count) if call_count else 0,
            "last_called_at": row.last_called_at,
            "health_status": self._health_status(call_count, failure_count),
        }

    def idle_tool_ids(self, *, days: int, limit: int = 200) -> list[str]:
        """有统计记录、但最近 N 天完全没有调用的工具（供淘汰扫描使用）。

        只返回 `tool_usage_daily` 里出现过的工具；从未被统计过的工具不在此列，
        避免把「统计上线前就已存在」误判成零调用。
        """
        cutoff = _utcnow_naive().date() - timedelta(days=max(int(days), 1))
        rows = (
            self.session.query(
                ToolUsageDaily.tool_id,
                func.max(ToolUsageDaily.stat_date).label("last_stat_date"),
                func.max(ToolUsageDaily.last_called_at).label("last_called_at"),
            )
            .group_by(ToolUsageDaily.tool_id)
            .having(func.max(ToolUsageDaily.stat_date) < cutoff)
            .limit(limit)
            .all()
        )
        return [str(row.tool_id) for row in rows]

    @staticmethod
    def _health_status(call_count: int, failure_count: int) -> str:
        if call_count < 5:
            return "healthy"
        failure_rate = failure_count / call_count if call_count else 0.0
        if failure_rate >= 0.8:
            return "unhealthy"
        if failure_rate >= 0.4:
            return "degraded"
        return "healthy"

    # ------------------------------------------------------------------ 运维

    def purge_before(self, before: date) -> int:
        """清理过期明细（默认保留 180 天，由调用方决定）。"""
        deleted = (
            self.session.query(ToolUsageDaily)
            .filter(ToolUsageDaily.stat_date < before)
            .delete(synchronize_session=False)
        )
        self.session.commit()
        return int(deleted or 0)


def _tool_name_from_tool_id(tool_id: str) -> str:
    """从标准 tool_id 提取可读工具名（最后一段）。"""
    text = str(tool_id or "")
    if not text:
        return ""
    return text.rsplit(":", 1)[-1][:256]
