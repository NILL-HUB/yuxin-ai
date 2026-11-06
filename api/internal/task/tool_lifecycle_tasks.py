"""工具生命周期淘汰 Celery 定时任务。

- ``sweep_tool_lifecycle``：每日执行三层淘汰（目录 stale / 实例禁用 / 使用零调用）。
  内部自带「统计未满观察期则只告警」的保护，不会在刚上线时误杀。
"""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.tool_lifecycle_tasks.sweep_tool_lifecycle",
    bind=True,
    max_retries=1,
    default_retry_delay=600,
)
def sweep_tool_lifecycle(self, dry_run: bool | None = None):
    """`dry_run=None` 时取 admin 配置的 `tool_lifecycle.sweep_dry_run`。"""
    try:
        from internal.service.tool_lifecycle_service import ToolLifecycleService

        result = ToolLifecycleService().sweep(dry_run=dry_run)
        logger.info("工具生命周期淘汰完成: %s", result)
        return result
    except Exception:
        logger.exception("工具生命周期淘汰任务失败")
        raise
