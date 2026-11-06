"""管理端 Agent 运行记录（工作台「运行与审计」的唯一 run 台账）。

为什么独立成表而不是从消息/审计反推：
- 对话只有消息，没有「这次唤醒是否成功、耗时多少、消耗多少 token」；
- invoke 只有审计，无法表达 running / drafted 的中间状态；
- 定时任务有 `schedule_task_run`，但属于用户域调度台账，不能承载管理员维度的
  「我的 Agent 最近跑得怎么样」。

本服务只做**台账写入与查询**，不复制执行逻辑；所有入口（chat / invoke /
schedule）在真正执行前后调用 `start` / `finish`。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from injector import inject

from internal.model.admin_workspace import AdminAgentRun
from pkg.sqlalchemy import SQLAlchemy


RUN_STATUS_RUNNING = "running"
RUN_STATUS_SUCCESS = "success"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_DRAFTED = "drafted"


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@inject
@dataclass
class AdminAgentRunService:
    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------

    def start(
        self,
        *,
        agent_id: UUID | None,
        admin_user_id: UUID,
        trigger: str,
        conversation_id: UUID | None = None,
        schedule_run_id: UUID | None = None,
        summary: dict[str, Any] | None = None,
    ) -> AdminAgentRun:
        """创建一条 running 记录。调用方必须在 finally 中 `finish`。"""
        run = AdminAgentRun(
            agent_id=agent_id,
            admin_user_id=admin_user_id,
            trigger=str(trigger or "chat"),
            status=RUN_STATUS_RUNNING,
            started_at=_utcnow_naive(),
            conversation_id=conversation_id,
            schedule_run_id=schedule_run_id,
            error_code="",
            error_message="",
            summary=summary or {},
        )
        with self.db.auto_commit():
            self.db.session.add(run)
        return run

    def finish(
        self,
        run: AdminAgentRun,
        *,
        status: str,
        tokens: int | None = None,
        error_code: str = "",
        error_message: str = "",
        summary: dict[str, Any] | None = None,
    ) -> AdminAgentRun:
        """落终态。状态只允许 success/failed/drafted，避免误把 running 写回。"""
        if status not in {RUN_STATUS_SUCCESS, RUN_STATUS_FAILED, RUN_STATUS_DRAFTED}:
            raise ValueError(f"非法运行终态：{status}")
        now = _utcnow_naive()
        started_at = getattr(run, "started_at", None) or now
        duration_ms = max(int((now - started_at).total_seconds() * 1000), 0)
        with self.db.auto_commit():
            self.db.session.add(run)
            run.status = status
            run.finished_at = now
            run.duration_ms = duration_ms
            if tokens is not None:
                run.tokens = int(tokens)
            run.error_code = str(error_code or "")[:64]
            run.error_message = str(error_message or "")[:4000]
            if summary is not None:
                run.summary = summary
        return run

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def get(self, run_id: UUID, *, admin_user_id: UUID | None = None) -> AdminAgentRun | None:
        query = self.db.session.query(AdminAgentRun).filter(AdminAgentRun.id == run_id)
        if admin_user_id is not None:
            query = query.filter(AdminAgentRun.admin_user_id == admin_user_id)
        return query.one_or_none()

    def list_runs(
        self,
        *,
        admin_user_id: UUID,
        agent_id: UUID | None = None,
        trigger: str = "",
        status: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> list[AdminAgentRun]:
        query = self.db.session.query(AdminAgentRun).filter(
            AdminAgentRun.admin_user_id == admin_user_id
        )
        if agent_id is not None:
            query = query.filter(AdminAgentRun.agent_id == agent_id)
        if trigger:
            query = query.filter(AdminAgentRun.trigger == str(trigger))
        if status:
            query = query.filter(AdminAgentRun.status == str(status))
        size = max(min(int(limit or 50), 200), 1)
        return (
            query.order_by(AdminAgentRun.started_at.desc())
            .offset(max(int(offset or 0), 0))
            .limit(size)
            .all()
        )

    def recent_failures(
        self,
        *,
        admin_user_id: UUID,
        limit: int = 20,
        since_hours: int = 24 * 30,
    ) -> list[AdminAgentRun]:
        since = _utcnow_naive() - timedelta(hours=max(int(since_hours), 1))
        return (
            self.db.session.query(AdminAgentRun)
            .filter(
                AdminAgentRun.admin_user_id == admin_user_id,
                AdminAgentRun.status == RUN_STATUS_FAILED,
                AdminAgentRun.started_at >= since,
            )
            .order_by(AdminAgentRun.started_at.desc())
            .limit(max(min(int(limit or 20), 100), 1))
            .all()
        )

    def stats(self, *, admin_user_id: UUID, since_hours: int = 24) -> dict[str, Any]:
        since = _utcnow_naive() - timedelta(hours=max(int(since_hours), 1))
        rows = (
            self.db.session.query(AdminAgentRun)
            .filter(
                AdminAgentRun.admin_user_id == admin_user_id,
                AdminAgentRun.started_at >= since,
            )
            .all()
        )
        succeeded = sum(1 for row in rows if row.status == RUN_STATUS_SUCCESS)
        failed = sum(1 for row in rows if row.status == RUN_STATUS_FAILED)
        drafted = sum(1 for row in rows if row.status == RUN_STATUS_DRAFTED)
        done = [row for row in rows if row.duration_ms is not None]
        avg_duration = (
            int(sum(int(row.duration_ms or 0) for row in done) / len(done))
            if done
            else 0
        )
        return {
            "total": len(rows),
            "success": succeeded,
            "failed": failed,
            "drafted": drafted,
            "running": sum(1 for row in rows if row.status == RUN_STATUS_RUNNING),
            "avg_duration_ms": avg_duration,
            "tokens": sum(int(row.tokens or 0) for row in rows),
        }
