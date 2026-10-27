"""系统资源回收站 Celery 定时任务。

提供到期销毁与容量巡检任务：
    - ``run_recycle_bin_expiration``: 每小时扫描回收站中已到留存期的条目并彻底销毁，
      清理已销毁（expired）的记录行，并对超出账号软上限的回收站做最旧优先清理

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

    到期销毁后追加**账号级软上限巡检**：删除请求里最多清 20 条，极端情况下仍可能
    高于软上限；本任务按占用降序挑账号，每账号单轮再清最多 20 条，随小时级任务收敛。

    Returns:
        ``{"purged", "failed", "total", "cleaned", "cap_enforcement"}`` 执行摘要
    """
    try:
        from internal.service.recycle_bin_service import RecycleBinService

        service = RecycleBinService()
        result = service.purge_and_cleanup_expired(
            limit=RecycleBinService.PURGE_BATCH_LIMIT
        )
        result["cap_enforcement"] = service.enforce_account_caps()
        logger.info("回收站到期销毁、记录清理与上限巡检完成: %s", result)
        return result
    except Exception:
        logger.exception("回收站到期销毁任务失败")
        raise self.retry()
