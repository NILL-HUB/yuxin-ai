"""管理端 Agent 运行记录的后台维护任务。

- ``cleanup_stale_runs``：把超过阈值仍 running 的 AdminAgentRun 标记为 failed。

背景（2026-11-24 实测）：`schedule_task_run` 与对话 run 都有僵尸回收，但
`admin_agent_run` 没有 —— worker 崩溃或进程重启后记录永久停在 running
（实测 11-20 的三条 + 当日一条在 /admin/m/runs 一直显示「运行中」）。
"""
import logging
import os
from datetime import UTC, datetime, timedelta

from celery import shared_task

logger = logging.getLogger(__name__)

# 与 schedule_task_run 的默认阈值对齐（8h ≈ Redis 执行锁 TTL）
ADMIN_AGENT_STALE_RUN_HOURS_DEFAULT = 8


@shared_task(
    name="internal.task.admin_agent_tasks.cleanup_stale_runs",
    bind=True,
    max_retries=2,
    default_retry_delay=60,
)
def cleanup_stale_runs(self):
    """把 started_at 超过阈值仍 running 的 AdminAgentRun 标记为 failed。

    阈值：env ``ADMIN_AGENT_STALE_RUN_HOURS``（默认 8h）。
    只动 ``status='running'`` 且 started_at 早于阈值的记录，成功/失败记录不受影响。
    """
    from internal.extension.database_extension import db
    from internal.model.admin_workspace import AdminAgentRun

    stale_hours = ADMIN_AGENT_STALE_RUN_HOURS_DEFAULT
    raw_hours = os.getenv("ADMIN_AGENT_STALE_RUN_HOURS", "").strip()
    if raw_hours:
        try:
            stale_hours = int(raw_hours)
        except (TypeError, ValueError):
            logger.warning("ADMIN_AGENT_STALE_RUN_HOURS 非法，使用默认 %dh: %r", stale_hours, raw_hours)

    now = datetime.now(UTC).replace(tzinfo=None)
    threshold = now - timedelta(hours=stale_hours)
    try:
        stale_runs = (
            db.session.query(AdminAgentRun)
            .filter(
                AdminAgentRun.status == "running",
                AdminAgentRun.started_at.isnot(None),
                AdminAgentRun.started_at < threshold,
            )
            .limit(500)
            .all()
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("查询管理端 Agent 僵尸运行记录失败: %s", exc)
        return {"cleaned": 0, "error": str(exc)}

    cleaned = 0
    for run in stale_runs:
        try:
            duration_ms = None
            if run.started_at is not None:
                duration_ms = max(0, int((now - run.started_at).total_seconds() * 1000))
            db.session.query(AdminAgentRun).filter(AdminAgentRun.id == run.id).update(
                {
                    "status": "failed",
                    "finished_at": now,
                    "duration_ms": duration_ms,
                    "error_code": "stale_run",
                    "error_message": "worker 中断/超时：运行超过 %d 小时仍未结束，判定为崩溃残留" % stale_hours,
                },
                synchronize_session=False,
            )
            cleaned += 1
        except Exception:  # noqa: BLE001
            logger.exception("标记管理端 Agent 僵尸运行记录失败 run_id=%s", run.id)
    try:
        db.session.commit()
    except Exception:  # noqa: BLE001
        db.session.rollback()
        logger.exception("提交管理端 Agent 僵尸清理失败")
        return {"cleaned": 0, "error": "commit failed"}
    if cleaned:
        logger.info("管理端 Agent 僵尸运行记录已清理 %d 条", cleaned)
    return {"cleaned": cleaned}
