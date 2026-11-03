"""Effect 队列 dispatcher（Celery beat 每 10 秒触发一次）。"""
import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.effect_tasks.dispatch_effects",
    bind=True,
    max_retries=2,
    default_retry_delay=10,
)
def dispatch_effects(self, limit: int = 50) -> dict:
    try:
        from internal.extension.database_extension import db
        from internal.service.effect_service import EffectService

        result = EffectService(db=db).dispatch_due(limit=limit)
        if result.get("handled") or result.get("failed") or result.get("purged"):
            logger.info("effect dispatcher: %s", result)
        return result
    except Exception:
        logger.exception("effect dispatcher 执行失败")
        raise
