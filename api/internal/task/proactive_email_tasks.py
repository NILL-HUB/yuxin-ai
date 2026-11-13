"""主动邮件回复轮询（Celery beat 每 2 分钟）。

为什么独立任务而不是在发送后等待：回复来自用户任意时间，必须持续轮询；
拉取/解析都要走 IMAP，放在独立任务里失败可重试且不影响其它任务。
"""

from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.proactive_email_tasks.poll_proactive_email_replies",
    soft_time_limit=120,
    max_retries=0,
)
def poll_proactive_email_replies() -> dict:
    """拉取系统邮箱未读回复，命中 outbox 则投递给小钰执行。"""
    from internal.service.proactive_email_service import ProactiveEmailService

    try:
        result = ProactiveEmailService().poll_replies()
    except Exception:
        logger.warning("主动邮件回复轮询失败", exc_info=True)
        return {"error": "poll_failed"}
    if result.get("processed") or result.get("failed"):
        logger.info("主动邮件回复轮询结果: %s", result)
    return result
