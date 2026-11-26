"""一次性回填 routing_log 的看板冗余列（task_type / agent_pool / tool_pool / model_name）。

背景：管理端「路由质量」页此前每次刷新都要解压 routing_decision（单行 50KB），
861 行耗时 358ms 且**线性于行数**；改为冗余标量列后查询降到毫秒级。
归一逻辑复用 ``RoutingQualityMetricsService.derive_metric_columns``（唯一权威），
本脚本只做存量回填，不参与业务主流程。

用法（容器内）：
    PYTHONPATH=/app/api python /app/api/scripts/backfill_routing_log_metrics.py [--batch 200]
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", type=int, default=200)
    args = parser.parse_args()

    from internal.extension.database_extension import db
    from internal.model.routing_log import RoutingLog
    from internal.service.routing_quality_metrics_service import (
        RoutingQualityMetricsService,
    )
    from pkg.sqlalchemy import SQLAlchemy  # noqa: F401  (确保扩展已初始化)

    total = 0
    updated = 0
    offset = 0
    while True:
        rows = (
            db.session.query(RoutingLog)
            .order_by(RoutingLog.created_at.asc())
            .offset(offset)
            .limit(args.batch)
            .all()
        )
        if not rows:
            break
        for log in rows:
            total += 1
            columns = RoutingQualityMetricsService.derive_metric_columns(
                routing_decision=log.routing_decision or {},
                task_classification=log.task_classification or {},
                agent_pool_hits=log.agent_pool_hits or [],
                tool_pool_hits=log.tool_pool_hits or [],
            )
            before = (
                log.task_type or "",
                log.agent_pool or "",
                log.tool_pool or "",
                log.model_name or "",
            )
            after = (
                columns["task_type"],
                columns["agent_pool"],
                columns["tool_pool"],
                columns["model_name"],
            )
            if before == after:
                continue
            log.task_type = columns["task_type"]
            log.agent_pool = columns["agent_pool"]
            log.tool_pool = columns["tool_pool"]
            log.model_name = columns["model_name"]
            updated += 1
        db.session.commit()
        offset += len(rows)

    print(f"scanned={total} updated={updated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
