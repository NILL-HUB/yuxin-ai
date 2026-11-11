"""清理 Neo4j 孤儿记忆节点（PG 投影已不存在，默认 dry-run）。

背景（2026-11-11 审计）：历史删除记忆时只删了 PG 行（子表 FK CASCADE 会清向量与
问法向量），**图节点漏删** → 实测 5356 个 MemoryNode 里 379 个是记忆类孤儿
（diary 118 / episode 203 / preference 17 / habit 11 / identity 16 / aversion 9 /
capability 2 / semantic 3）。孤儿会被 BM25 与图扩展召回，但 JOIN 不到 PG 行，
表现为噪声或静默过滤。

**不碰 `entity` 节点**：Entity 是「只存图、无 PG 投影」的设计（2394 个，PG 里 0 行），
删了会破坏关系网络。也不碰 Community / Topic / Skill 等非记忆标签。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/clean_orphan_graph_nodes.py           # 只看
    PYTHONPATH=/app/api python scripts/memory_eval/clean_orphan_graph_nodes.py --apply   # 执行
"""

from __future__ import annotations

import argparse

from app.http.app import app

# 有 PG 投影的记忆类型（与 user_memory.memory_type 同一口径）。
# 排除 entity：设计上只存图。
_MEMORY_TYPES = (
    "diary",
    "episode",
    "preference",
    "habit",
    "identity",
    "goal",
    "aversion",
    "capability",
    "secret",
    "semantic",
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正删除（默认只看数量）")
    args = ap.parse_args()

    with app.app_context():
        from internal.extension.database_extension import db
        from sqlalchemy import text

        driver = app.extensions.get("neo4j")
        if driver is None:
            from internal.extension.neo4j_extension import neo4j_driver as driver
        if driver is None:
            print("neo4j driver 不可用，退出")
            return

        pg = {
            str(r[0])
            for r in db.session.execute(
                text(
                    """SELECT embedding_node_id::text FROM user_memory
                       WHERE embedding_node_id IS NOT NULL"""
                )
            ).fetchall()
        }
        with driver.session() as session:
            rows = session.run(
                """MATCH (n:MemoryNode)
                   WHERE coalesce(n.memory_type,'') IN $types
                   RETURN n.node_id AS node_id""",
                types=list(_MEMORY_TYPES),
            ).data()
        orphans = [r["node_id"] for r in rows if r["node_id"] and str(r["node_id"]) not in pg]
        print("memory_nodes=%d pg_refs=%d orphans=%d" % (len(rows), len(pg), len(orphans)))
        if not orphans:
            return
        if not args.apply:
            print("DRY-RUN：加 --apply 执行删除（只删记忆类孤立节点，不碰 entity）")
            return

        deleted = 0
        with driver.session() as session:
            for chunk_start in range(0, len(orphans), 500):
                chunk = orphans[chunk_start : chunk_start + 500]
                rec = session.run(
                    "MATCH (n:MemoryNode) WHERE n.node_id IN $ids "
                    "DETACH DELETE n RETURN count(*) AS n",
                    ids=chunk,
                ).single()
                deleted += int((rec or {}).get("n") or 0)
        print("neo4j_deleted=%d" % deleted)


if __name__ == "__main__":
    main()
