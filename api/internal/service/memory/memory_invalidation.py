"""记忆失效的单一权威入口：图节点 + PG 投影同时失效（2026-11-28 审计收口）。

为什么需要
----------
「图节点失效 → PG 投影同步失效」此前散在四处各写一套：
写时冲突（`write_time_conflict_resolver`）、每日批量冲突（`conflict_detector`）、
主题聚合归档（`_archive_aggregate_members`）、冗余合并（`_merge_nodes`）。
其中两处只改图、一处取错 db 句柄、一处用错 id 类型，导致同一记忆在不同
召回通道可见性分裂。这里收敛成唯一入口，四处只调用本函数。

调用方约定
----------
- `node_ids`：图节点 id（= `user_memory.embedding_node_id`）——图侧与 PG 侧都按它匹配；
- `projection_ids`：`user_memory.id`（系统写入路径与图 id 不同，归档按行 id 更直接）；
- `status`：写入的失效状态（deprecated / superseded / aggregated / merged）；
- `extra_props`：图节点附加属性（如 deprecated_reason、superseded_by）。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Iterable

logger = logging.getLogger(__name__)


def invalidate_memory_nodes(
    *,
    owner_key: str = "",
    node_ids: Iterable[str] | None = None,
    projection_ids: Iterable[str] | None = None,
    status: str = "deprecated",
    set_inactive: bool = True,
    extra_props: dict | None = None,
) -> dict:
    """把图节点与 PG 投影行同时置为失效状态（幂等，失败不回滚已成功的一侧）。

    Returns:
        ``{"graph_updated": int, "projection_updated": int}``；无法连接的一方计 0。
    """
    node_list = [str(item) for item in (node_ids or []) if item]
    projection_list = [str(item) for item in (projection_ids or []) if item]
    result = {"graph_updated": 0, "projection_updated": 0}
    if not node_list and not projection_list:
        return result

    now = datetime.now(UTC).isoformat()

    # ---- 图侧 ----
    if node_list:
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.extension.neo4j_extension import get_driver

            driver = get_driver()
            if driver is not None:
                owner = MemoryOwnerKey.parse(owner_key) if owner_key else None
                where = owner.neo4j_filter_condition("n") if owner else "true"
                props = {
                    "status": str(status),
                    "is_active": False if set_inactive else True,
                    "t_invalidated_at": now,
                    **(extra_props or {}),
                }
                with driver.session() as session:
                    record = session.run(
                        f"""
                        MATCH (n)
                        WHERE n.node_id IN $ids AND {where}
                        SET n += $props
                        RETURN count(n) AS c
                        """,
                        {"ids": node_list, "props": props},
                    ).single()
                result["graph_updated"] = int((record or {}).get("c") or 0)
        except Exception:
            logger.warning(
                "invalidate_memory_nodes: 图侧失效失败 status=%s", status, exc_info=True
            )

    # ---- PG 投影侧 ----
    try:
        from sqlalchemy import text as _text

        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db

        clauses: list[str] = []
        params: dict = {"status": str(status)}
        if node_list:
            clauses.append("um.embedding_node_id = ANY(:node_ids)")
            params["node_ids"] = node_list
        if projection_list:
            clauses.append("um.id::text = ANY(:projection_ids)")
            params["projection_ids"] = projection_list
        match = " OR ".join(clauses)

        owner_where = ""
        if owner_key:
            owner = MemoryOwnerKey.parse(owner_key)
            owner_where, owner_binds = owner.pg_sql_predicate("um")
            owner_where = f" AND {owner_where}"
            params.update(owner_binds)

        updated = db.session.execute(
            _text(
                f"UPDATE user_memory um SET status = :status, "
                f"updated_at = CURRENT_TIMESTAMP(0) "
                f"WHERE ({match}){owner_where} AND um.status = 'active'"
            ),
            params,
        ).rowcount
        db.session.commit()
        result["projection_updated"] = int(updated or 0)
    except Exception:
        logger.warning(
            "invalidate_memory_nodes: PG 投影失效失败 status=%s", status, exc_info=True
        )
        try:
            from internal.extension.database_extension import db as _db

            _db.session.rollback()
        except Exception:
            pass

    # 词面索引缓存同步失效：否则归档/废弃后 TTL（默认 600s）内仍会被词面
    # 通道召回（2026-11-28 审计）。放在单一失效入口，所有调用方自动覆盖。
    if owner_key:
        try:
            from internal.service.memory.lexical_recall import LexicalRecallService

            LexicalRecallService().invalidate(owner_key)
        except Exception:
            logger.debug("invalidate_memory_nodes: 词面索引失效失败", exc_info=True)

    return result
