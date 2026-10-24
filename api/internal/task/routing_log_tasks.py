"""路由日志留存清理 Celery 定时任务。

- ``cleanup_expired_routing_logs``：每日按 global_control_config.routing_log.retention_days
  删除过期路由日志。

历史状态：留存天数曾被写进 orchestration_feature_flag.fallback_behavior，但没有任何
任务读取，routing_log 只增不减。本任务与 RoutingLogService 写入侧共用同一配置。
"""
import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.routing_log_tasks.cleanup_expired_routing_logs",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def cleanup_expired_routing_logs(self):
    """删除超过留存期的路由日志。

    Returns:
        ``{"deleted": int, "retention_days": int}`` 执行摘要
    """
    try:
        from internal.extension.database_extension import db
        from internal.service.routing_log_service import RoutingLogService

        result = RoutingLogService(db=db).purge_expired()
        logger.info("路由日志留存清理完成: %s", result)
        return result
    except Exception:
        logger.exception("路由日志留存清理任务失败")
        raise self.retry()
