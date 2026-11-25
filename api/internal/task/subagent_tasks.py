"""子代理后台巡检（beat 每分钟）。

解决：spawn_subagent 是 daemon 线程 + Redis 快照，线程卡死或进程重启后没有
任何访问路径会改状态，名册/任务坞会永久显示「运行中」。巡检按「无进展」事实
自愈：120s 标 stalled（只读提示），30min 转 interrupted 并写停止标记。

注意：多 worker 环境下不能用「进程 epoch 不一致」判死（API 与 Celery 是不同进程，
子代理可能合法地跑在另一个 worker 里）；存活判据只有心跳 last_activity_at。
"""
from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="internal.task.subagent_tasks.reconcile_subagents")
def reconcile_subagents() -> dict:
    """扫描全部子代理快照并做无进展自愈。"""
    from app.http.module import injector
    from redis import Redis

    from internal.service.subagent_control_service import SubagentControlService

    service = SubagentControlService(redis_client=injector.get(Redis))
    result = service.reconcile_all()
    if result.get("active_before") != result.get("active_after"):
        logger.warning(
            "子代理巡检收口 %s 个无进展记录（active %s → %s，scanned=%s）",
            int(result.get("active_before", 0)) - int(result.get("active_after", 0)),
            result.get("active_before"),
            result.get("active_after"),
            result.get("scanned"),
        )
    return result
