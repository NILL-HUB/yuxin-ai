"""工具审批兜底扫描 Celery 定时任务。

- ``scan_stale_confirmations``：每小时扫描到期仍未决的待审批记录并取消。

语义边界（用户明确要求）：**绝不"超时自动继续"**，只可能超时取消；
用户可在审批中心重新发起。取消时逐条广播决议事件，让各端收起确认卡。
"""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.tool_confirmation_tasks.scan_stale_confirmations",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def scan_stale_confirmations(self):
    """扫描到期待审批记录并取消。

    Returns:
        ``{"expired": int, "scanned": int}`` 执行摘要
    """
    try:
        from internal.extension.database_extension import db
        from internal.service.tool_confirmation_service import ToolConfirmationService

        result = ToolConfirmationService(db=db).expire_stale_confirmations()
        logger.info("工具审批兜底扫描完成: %s", result)
        return result
    except Exception:
        logger.exception("工具审批兜底扫描任务失败")
        raise
