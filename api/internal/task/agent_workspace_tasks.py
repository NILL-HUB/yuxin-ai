"""会员工作区的定时运维任务（P1，2026-12-10）。

三类动作，全部是「按事实收敛」，不做激进清理：

| 任务 | 频率 | 动作 |
|---|---|---|
| `refresh_agent_hosts` | 每 2 分钟 | 探活所有工作机，更新 healthy/offline 与容量计数 |
| `stop_idle_agent_workspaces` | 每 5 分钟 | 空闲超阈值 → stop 容器（**保留卷**，下次唤醒 <2s） |
| `destroy_dormant_agent_workspaces` | 每日 04:10 | 长期未使用 → 销毁容器（**保留卷**，可恢复） |

为什么探活不放在每次工具调用前：工具调用已经由 `ensure_workspace` 按
「容器不存在/不可达」自动重建，探活的价值是**提前发现坏机器、别把用户派过去**，
属于后台收敛，不该给用户请求加延迟。

`enabled=False` 时三个任务都直接返回（不产生任何工作机流量）。
"""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.agent_workspace_tasks.refresh_agent_hosts",
    bind=True,
    max_retries=1,
    default_retry_delay=60,
)
def refresh_agent_hosts(self):
    try:
        from internal.service.workspace_scheduler import WorkspaceScheduler

        result = WorkspaceScheduler().refresh_all()
        if result.get("offline"):
            logger.warning("工作机探活：%s", result)
        else:
            logger.info("工作机探活：%s", result)
        return result
    except Exception:
        logger.exception("工作机探活任务失败")
        raise


@shared_task(
    name="internal.task.agent_workspace_tasks.stop_idle_agent_workspaces",
    bind=True,
    max_retries=1,
    default_retry_delay=120,
)
def stop_idle_agent_workspaces(self):
    try:
        from internal.service.agent_workspace_service import AgentWorkspaceService

        result = AgentWorkspaceService().stop_idle_workspaces()
        if result.get("stopped") or result.get("failed"):
            logger.info("空闲工作区休眠：%s", result)
        return result
    except Exception:
        logger.exception("空闲工作区休眠任务失败")
        raise


@shared_task(
    name="internal.task.agent_workspace_tasks.destroy_dormant_agent_workspaces",
    bind=True,
    max_retries=1,
    default_retry_delay=600,
)
def destroy_dormant_agent_workspaces(self):
    try:
        from internal.service.agent_workspace_service import AgentWorkspaceService

        result = AgentWorkspaceService().destroy_dormant_workspaces()
        if result.get("destroyed") or result.get("failed"):
            logger.info("沉睡工作区回收：%s", result)
        return result
    except Exception:
        logger.exception("沉睡工作区回收任务失败")
        raise
