"""任务质量看板聚合服务（管理端只读）。

单一口径：解决率 / 负反馈率 / 工具失败率都从 `task_episode` 与 `message_feedback`
直接聚合，不在前端二次计算。全量聚合走 SQL，明细分页走 ORM。

隐私：明细只返回归一化任务指纹（截断），不返回原始 query。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from injector import inject
from sqlalchemy import case, func

from internal.model import MessageFeedback, TaskEpisode
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .routing_log_service import RoutingLogService

# 维度白名单：禁止把任意列名拼进 group by
_DISTRIBUTION_COLUMNS = {
    "outcome": TaskEpisode.outcome,
    "attribution": TaskEpisode.attribution,
    "task_category": TaskEpisode.task_category,
}
_OUTCOMES = ("pending", "resolved", "unresolved", "failed", "abandoned")


def _rate(numerator, denominator) -> float:
    total = float(denominator or 0)
    if total <= 0:
        return 0.0
    return round(float(numerator or 0) / total, 4)


@inject
@dataclass
class QualityInsightService(BaseService):
    db: SQLAlchemy

    @staticmethod
    def _window(query, start_at, end_at):
        start_at, end_at = RoutingLogService._normalize_window(start_at, end_at)
        if start_at is not None:
            query = query.filter(TaskEpisode.created_at >= start_at)
        if end_at is not None:
            query = query.filter(TaskEpisode.created_at <= end_at)
        return query

    def overview(self, *, start_at=None, end_at=None) -> dict[str, Any]:
        query = self._window(self.db.session.query(TaskEpisode), start_at, end_at)
        row = query.with_entities(
            func.count().label("total"),
            *[
                func.sum(case((TaskEpisode.outcome == outcome, 1), else_=0)).label(outcome)
                for outcome in _OUTCOMES
            ],
            func.coalesce(func.sum(TaskEpisode.tool_calls), 0).label("tool_calls"),
            func.coalesce(func.sum(TaskEpisode.tool_failures), 0).label("tool_failures"),
            func.coalesce(func.avg(TaskEpisode.latency_ms), 0).label("avg_latency_ms"),
            func.coalesce(func.avg(TaskEpisode.tool_calls), 0).label("avg_tool_calls"),
        ).one()

        total = int(row.total or 0)
        by_outcome = {outcome: int(getattr(row, outcome) or 0) for outcome in _OUTCOMES}

        feedback_query = self.db.session.query(
            func.count().label("total"),
            func.sum(case((MessageFeedback.rating == "positive", 1), else_=0)).label("positive"),
            func.sum(case((MessageFeedback.rating == "negative", 1), else_=0)).label("negative"),
        )
        fb_start, fb_end = RoutingLogService._normalize_window(start_at, end_at)
        if fb_start is not None:
            feedback_query = feedback_query.filter(MessageFeedback.created_at >= fb_start)
        if fb_end is not None:
            feedback_query = feedback_query.filter(MessageFeedback.created_at <= fb_end)
        fb_row = feedback_query.one()

        feedback_total = int(fb_row.total or 0)
        feedback_negative = int(fb_row.negative or 0)
        tool_calls = int(row.tool_calls or 0)
        tool_failures = int(row.tool_failures or 0)

        return {
            "total": total,
            "by_outcome": by_outcome,
            "resolution_rate": _rate(by_outcome["resolved"], total),
            "unresolved_rate": _rate(by_outcome["unresolved"], total),
            "failure_rate": _rate(by_outcome["failed"], total),
            "abandon_rate": _rate(by_outcome["abandoned"], total),
            "tool_calls": tool_calls,
            "tool_failures": tool_failures,
            "tool_failure_rate": _rate(tool_failures, tool_calls),
            "avg_latency_ms": round(float(row.avg_latency_ms or 0), 1),
            "avg_tool_calls": round(float(row.avg_tool_calls or 0), 2),
            "feedback_total": feedback_total,
            "feedback_positive": int(fb_row.positive or 0),
            "feedback_negative": feedback_negative,
            "negative_rate": _rate(feedback_negative, feedback_total),
        }

    def trend(self, *, start_at=None, end_at=None, bucket: str = "day") -> list[dict[str, Any]]:
        normalized_bucket = "hour" if str(bucket or "").strip().lower() == "hour" else "day"
        bucket_expr = func.date_trunc(normalized_bucket, TaskEpisode.created_at)
        query = self._window(
            self.db.session.query(
                bucket_expr.label("bucket"),
                func.count().label("total"),
                *[
                    func.sum(case((TaskEpisode.outcome == outcome, 1), else_=0)).label(outcome)
                    for outcome in _OUTCOMES
                ],
            ),
            start_at,
            end_at,
        )
        rows = query.group_by(bucket_expr).order_by(bucket_expr.asc()).all()
        return [
            {
                "date": row.bucket.strftime("%Y-%m-%d %H:%M" if normalized_bucket == "hour" else "%Y-%m-%d")
                if isinstance(row.bucket, datetime)
                else str(row.bucket or ""),
                "total": int(row.total or 0),
                **{outcome: int(getattr(row, outcome) or 0) for outcome in _OUTCOMES},
            }
            for row in rows
        ]

    def distribution(
        self, *, dimension: str = "outcome", start_at=None, end_at=None
    ) -> list[dict[str, Any]]:
        column = _DISTRIBUTION_COLUMNS.get(str(dimension or "").strip().lower())
        if column is None:
            raise ValueError("dimension 仅支持 outcome / attribution / task_category")
        query = self._window(
            self.db.session.query(column.label("key"), func.count().label("value")),
            start_at,
            end_at,
        )
        if dimension == "attribution":
            query = query.filter(TaskEpisode.attribution != "")
        rows = query.group_by(column).order_by(func.count().desc()).all()
        return [
            {"key": str(row.key or "").strip() or "unknown", "value": int(row.value or 0)}
            for row in rows
        ]

    def page(
        self,
        *,
        start_at=None,
        end_at=None,
        outcome: str = "",
        attribution: str = "",
        category: str = "",
        current_page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        page = max(int(current_page or 1), 1)
        size = max(min(int(page_size or 20), 100), 1)

        query = self._window(self.db.session.query(TaskEpisode), start_at, end_at)
        if outcome:
            query = query.filter(TaskEpisode.outcome == str(outcome))
        if attribution:
            query = query.filter(TaskEpisode.attribution == str(attribution))
        if category:
            query = query.filter(TaskEpisode.task_category == str(category))

        total = query.count()
        rows = (
            query.order_by(TaskEpisode.created_at.desc())
            .offset((page - 1) * size)
            .limit(size)
            .all()
        )
        return {
            "list": [self._serialize_episode(item) for item in rows],
            "paginator": {
                "total_record": total,
                "current_page": page,
                "page_size": size,
                "total_page": (total + size - 1) // size,
            },
        }

    def feedback_page(
        self,
        *,
        start_at=None,
        end_at=None,
        rating: str = "",
        current_page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        page = max(int(current_page or 1), 1)
        size = max(min(int(page_size or 20), 100), 1)

        start_at, end_at = RoutingLogService._normalize_window(start_at, end_at)
        query = self.db.session.query(MessageFeedback)
        if start_at is not None:
            query = query.filter(MessageFeedback.created_at >= start_at)
        if end_at is not None:
            query = query.filter(MessageFeedback.created_at <= end_at)
        if rating:
            query = query.filter(MessageFeedback.rating == str(rating))

        total = query.count()
        rows = (
            query.order_by(MessageFeedback.created_at.desc())
            .offset((page - 1) * size)
            .limit(size)
            .all()
        )
        return {
            "list": [
                {
                    "id": str(item.id),
                    "account_id": str(item.account_id),
                    "conversation_id": str(item.conversation_id),
                    "message_id": str(item.message_id),
                    "rating": str(item.rating or ""),
                    "reason": str(item.reason or ""),
                    "comment": str(item.comment or "")[:500],
                    "created_at": int(item.created_at.timestamp()) if item.created_at else 0,
                }
                for item in rows
            ],
            "paginator": {
                "total_record": total,
                "current_page": page,
                "page_size": size,
                "total_page": (total + size - 1) // size,
            },
        }

    def agent_health(self, *, app_id, days: int = 14) -> dict[str, Any]:
        """单个 Agent 的健康指标（免审批进化的质量门禁用）。

        当前窗口与「前一个同长窗口」对比：解决率不得低于基线 -5pp、
        未解决率不得高于基线 +5pp，否则 `degraded=True`（拒绝发布）。
        任一窗口样本 <20 时 `low_sample=True`，调用方保留门禁但不拦截。
        """
        window = max(int(days), 1)
        now = datetime.now(UTC).replace(tzinfo=None)
        current_cutoff = now - timedelta(days=window)
        baseline_cutoff = now - timedelta(days=window * 2)
        current = self._episode_window_stats(app_id, current_cutoff, now)
        baseline = self._episode_window_stats(app_id, baseline_cutoff, current_cutoff)
        low_sample = current["total"] < 20 or baseline["total"] < 20
        degraded = False
        if not low_sample:
            degraded = (
                current["resolution_rate"] < baseline["resolution_rate"] - 0.05
                or current["unresolved_rate"] > baseline["unresolved_rate"] + 0.05
            )
        return {
            "app_id": str(app_id),
            "window_days": window,
            **current,
            "baseline": baseline,
            "low_sample": low_sample,
            "degraded": degraded,
        }

    def _episode_window_stats(self, app_id, start, end) -> dict[str, Any]:
        row = (
            self.db.session.query(
                func.count().label("total"),
                func.sum(case((TaskEpisode.outcome == "resolved", 1), else_=0)).label("resolved"),
                func.sum(case((TaskEpisode.outcome == "unresolved", 1), else_=0)).label("unresolved"),
                func.sum(case((TaskEpisode.outcome == "failed", 1), else_=0)).label("failed"),
                func.coalesce(func.sum(TaskEpisode.tool_calls), 0).label("tool_calls"),
                func.coalesce(func.sum(TaskEpisode.tool_failures), 0).label("tool_failures"),
            )
            .filter(
                TaskEpisode.agent_ids.contains([str(app_id)]),
                TaskEpisode.created_at >= start,
                TaskEpisode.created_at < end,
            )
            .one()
        )
        total = int(row.total or 0)
        return {
            "total": total,
            "resolved": int(row.resolved or 0),
            "unresolved": int(row.unresolved or 0),
            "failed": int(row.failed or 0),
            "resolution_rate": _rate(row.resolved, total),
            "unresolved_rate": _rate(row.unresolved, total),
            "tool_failure_rate": _rate(row.tool_failures, row.tool_calls),
        }

    def _serialize_episode(self, item: TaskEpisode) -> dict[str, Any]:
        return {
            "id": str(item.id),
            "message_id": str(item.message_id),
            "account_id": str(item.account_id),
            "conversation_id": str(item.conversation_id),
            "app_id": str(item.app_id) if item.app_id else "",
            "task_category": str(item.task_category or ""),
            # 只展示归一化指纹（截断），不返回原始 query，降低隐私面
            "task_signature": str(item.task_signature or "")[:120],
            "outcome": str(item.outcome or ""),
            "end_reason": str(item.end_reason or ""),
            "attribution": str(item.attribution or ""),
            "tool_calls": int(item.tool_calls or 0),
            "tool_failures": int(item.tool_failures or 0),
            "tool_blocked": int(item.tool_blocked or 0),
            "subtask_total": int(item.subtask_total or 0),
            "subtask_failed": int(item.subtask_failed or 0),
            "latency_ms": int(item.latency_ms or 0),
            "total_token_count": int(item.total_token_count or 0),
            "total_price": float(item.total_price or 0),
            "user_reaction": item.user_reaction or {},
            "created_at": int(item.created_at.timestamp()) if item.created_at else 0,
        }
