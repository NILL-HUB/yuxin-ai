"""记忆投影孤儿对账：PG 投影行的 embedding_node_id 在图中不存在。

为什么需要
----------
图节点写入失败/被清理后，PG 投影行可能残留（历史「补偿标记」路径）。
这些行会让向量召回返回无法回表、无法访问反馈的候选（2026-11-28 审计）。

用法（容器内）::

    # 只报告
    PYTHONPATH=/app/api python scripts/memory_eval/audit_orphan_projections.py
    # 定向删除（先删媒体资产，再删投影行；向量分表随 FK 级联）
    PYTHONPATH=/app/api python scripts/memory_eval/audit_orphan_projections.py --delete
"""

from __future__ import annotations

import argparse

from app.http.app import app

BATCH = 500


def _chunks(items: list[str], size: int = BATCH):
    for index in range(0, len(items), size):
        yield items[index : index + size]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delete", action="store_true", help="删除孤儿投影行（默认只报告）")
    args = ap.parse_args()

    with app.app_context():
        from sqlalchemy import text

        from internal.extension.database_extension import db
        from internal.extension.neo4j_extension import get_driver

        ids = [
            str(row[0])
            for row in db.session.execute(
                text(
                    "SELECT embedding_node_id FROM user_memory "
                    "WHERE embedding_node_id IS NOT NULL AND embedding_node_id <> ''"
                )
            ).all()
        ]
        print(f"PG 投影总数: {len(ids)}")

        driver = get_driver()
        if driver is None:
            raise SystemExit("Neo4j 不可用，无法对账")

        existing: set[str] = set()
        for chunk in _chunks(ids):
            with driver.session() as session:
                for record in session.run(
                    "MATCH (n) WHERE n.node_id IN $ids RETURN n.node_id AS id",
                    ids=chunk,
                ):
                    existing.add(str(record["id"]))

        orphans = [item for item in ids if item not in existing]
        print(f"图中存在: {len(existing)}  孤儿投影: {len(orphans)}")
        for item in orphans[:20]:
            print("  orphan:", item)

        if not args.delete or not orphans:
            return

        deleted = 0
        for chunk in _chunks(orphans):
            db.session.execute(
                text(
                    "DELETE FROM memory_media_asset WHERE memory_id IN "
                    "(SELECT id FROM user_memory WHERE embedding_node_id = ANY(:ids))"
                ),
                {"ids": chunk},
            )
            deleted += int(
                db.session.execute(
                    text("DELETE FROM user_memory WHERE embedding_node_id = ANY(:ids)"),
                    {"ids": chunk},
                ).rowcount
                or 0
            )
            db.session.commit()
        print(f"已删除孤儿投影: {deleted}")


if __name__ == "__main__":
    main()
