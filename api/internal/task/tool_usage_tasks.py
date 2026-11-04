"""工具级调用统计 Celery 定时任务。

- ``rollup_tool_usage``：把 `audit_log(action='tool_invocation')` 按天聚合进
  `tool_usage_daily`，作为 ToolRanker 权重、淘汰判定、自动审批证据的唯一数据源。

默认补跑最近 2 天（今天 + 昨天）：跨日边界时昨天的尾部调用不会丢；
同一天重复执行是幂等覆盖，不会累加。
"""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.tool_usage_tasks.rollup_tool_usage",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def rollup_tool_usage(self, days: int = 2):
    try:
        from internal.service.tool_usage_service import ToolUsageService

        result = ToolUsageService().rollup_recent(days=days)
        logger.info("工具调用统计聚合完成: %s", result)
        return result
    except Exception:
        logger.exception("工具调用统计聚合任务失败")
        raise
