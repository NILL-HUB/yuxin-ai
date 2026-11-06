"""工具目录同步与获取提案 Celery 定时任务。

- ``sync_tool_catalog``：每小时增量拉取官方 MCP Registry 元数据（只存索引，不安装）。
- ``sweep_tool_acquisitions``：每日把能力缺口聚合成提案、收尾到期观察期。
- ``finalize_tool_observations``：观察期转正/回滚（并入 sweep 也可，独立便于手动触发）。
"""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.tool_catalog_tasks.sync_tool_catalog",
    bind=True,
    max_retries=2,
    default_retry_delay=600,
)
def sync_tool_catalog(self, max_pages: int = 0, sources: list[str] | None = None):
    """同步启用的目录源（默认按 admin 配置；`max_pages=0` 取配置上限）。"""
    try:
        from internal.service.tool_catalog_service import ToolCatalogService

        result = ToolCatalogService().sync_all_sources(
            sources=sources or None,
            max_pages=max_pages or None,
        )
        logger.info("工具目录同步: %s", result)
        return result
    except Exception:
        logger.exception("工具目录同步任务失败")
        raise


@shared_task(
    name="internal.task.tool_catalog_tasks.sweep_tool_acquisitions",
    bind=True,
    max_retries=1,
    default_retry_delay=300,
)
def sweep_tool_acquisitions(self, days: int = 14, min_count: int = 3):
    try:
        from internal.service.tool_acquisition_service import ToolAcquisitionService

        service = ToolAcquisitionService()
        clusters = service.list_gap_clusters(days=days, min_count=min_count)
        created = []
        for cluster in clusters:
            result = service.create_proposal(
                gap_key=cluster["gap_key"],
                gap_descriptor=cluster["descriptor"],
                evidence={
                    "count": cluster["count"],
                    "accounts": cluster["accounts"],
                    "last_seen": str(cluster["last_seen"] or ""),
                },
            )
            created.append({"gap_key": cluster["gap_key"], **result})
        finalized = service.finalize_observations()
        logger.info("工具获取提案扫描完成 clusters=%s finalized=%s", len(clusters), finalized)
        return {"clusters": len(clusters), "created": created, "finalized": finalized}
    except Exception:
        logger.exception("工具获取提案扫描任务失败")
        raise
