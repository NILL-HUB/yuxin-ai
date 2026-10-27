"""系统资源回收站 Celery 定时任务。

提供到期销毁任务：
    - ``run_recycle_bin_expiration``: 每小时扫描回收站中已到留存期的条目并彻底销毁，
      并清理已销毁（expired）的记录行

回收站不可手动清空，条目只能到期后由本任务销毁。销毁与记录清理必须成对执行：
只销毁不清理会让 expired 行与其 JSONB 快照永久滞留（历史断链）。
"""
import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.recycle_bin_tasks.run_recycle_bin_expiration",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def run_recycle_bin_expiration(self):
    """扫描回收站中已到留存期的条目并彻底销毁，再清理 expired 记录。

    单轮最多处理 ``RecycleBinService.PURGE_BATCH_LIMIT`` 条，避免一次加载全部
    到期快照；剩余条目下一轮（每小时）继续。销毁失败（如桌面离线）保持 pending
    待重试，不影响其他条目。

    Returns:
        ``{"purged": int, "failed": int, "total": int, "cleaned": int}`` 执行摘要
    """
    try:
        from internal.service.recycle_bin_service import RecycleBinService

        service = RecycleBinService()
        result = service.purge_and_cleanup_expired(
            limit=RecycleBinService.PURGE_BATCH_LIMIT
        )
        logger.info("回收站到期销毁与记录清理完成: %s", result)
        return result
    except Exception:
        logger.exception("回收站到期销毁任务失败")
        raise self.retry()
