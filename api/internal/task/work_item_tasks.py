"""工作项对账与清理（Celery beat）。"""
import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="internal.task.work_item_tasks.reconcile_work_items")
def reconcile_work_items(limit: int = 200) -> dict:
    try:
        from internal.extension.database_extension import db
        from internal.extension.redis_extension import redis_client
        from internal.service.work_item_service import WorkItemService

        result = WorkItemService(db=db, redis_client=redis_client).reconcile(limit=limit)
        if result.get("fixed"):
            logger.info("工作项对账完成: %s", result)
        return result
    except Exception:
        logger.exception("工作项对账失败")
        raise


@shared_task(name="internal.task.work_item_tasks.cleanup_work_items")
def cleanup_work_items(retention_days: int = 30, limit: int = 500) -> dict:
    try:
        from internal.extension.database_extension import db
        from internal.extension.redis_extension import redis_client
        from internal.service.work_item_service import WorkItemService

        result = WorkItemService(db=db, redis_client=redis_client).cleanup(
            retention_days=retention_days, limit=limit
        )
        if result.get("deleted"):
            logger.info("工作项清理完成: %s", result)
        return result
    except Exception:
        logger.exception("工作项清理失败")
        raise
