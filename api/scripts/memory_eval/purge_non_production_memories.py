"""彻底清理非生产记忆（只保留显式白名单账号），默认 dry-run。

适用场景：开发/测试环境里堆了大量压测、自动化测试、一次性验证产生的记忆，
需要「从新规范重新开始」时使用。**不是**按内容判垃圾——那是
`clean_garbage_memories.py` 的职责；本脚本按**主体归属**清理，只留白名单。

安全约束：
- 必须显式传 `--keep-email` / `--keep-name`（至少一个），否则拒绝执行——防止
  手滑把整个库清空；
- 默认 dry-run，先打印「将保留 / 将删除」的主体清单与数量；
- 删除 PG 行（子表 FK CASCADE 清向量与问法向量）并同步删 Neo4j 对应节点。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/purge_non_production_memories.py \
        --keep-email realpath_p0@realpath2.local --keep-email xiaobai@novice.local --keep-name NILL
    # 确认清单后加 --apply
"""

from __future__ import annotations

import argparse

from app.http.app import app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep-email", action="append", default=[], help="保留的账号 email（可多次）")
    ap.add_argument("--keep-name", action="append", default=[], help="保留的账号 name（可多次）")
    ap.add_argument("--apply", action="store_true", help="真正执行删除（默认只看清单）")
    args = ap.parse_args()

    if not args.keep_email and not args.keep_name:
        raise SystemExit("拒绝执行：必须至少指定一个 --keep-email 或 --keep-name")

    with app.app_context():
        from internal.extension.database_extension import db
        from sqlalchemy import text

        keep_ids: set[str] = set()
        for email in args.keep_email:
            v = db.session.execute(
                text("SELECT id::text FROM account WHERE email=:e"), {"e": email}
            ).scalar()
            if v:
                keep_ids.add(str(v))
            else:
                print("WARN 未找到账号 email=%s" % email)
        for name in args.keep_name:
            vs = db.session.execute(
                text("SELECT id::text FROM account WHERE name=:n"), {"n": name}
            ).fetchall()
            for (v,) in vs:
                keep_ids.add(str(v))
            if not vs:
                print("WARN 未找到账号 name=%s" % name)
        print("keep_accounts=%d" % len(keep_ids))

        rows = db.session.execute(
            text(
                """SELECT um.id::text, um.embedding_node_id::text,
                          um.owner_account_id::text
                   FROM user_memory um WHERE um.status='active'"""
            )
        ).fetchall()
        drop = [r for r in rows if str(r[2]) not in keep_ids]
        print("active=%d keep=%d drop=%d" % (len(rows), len(rows) - len(drop), len(drop)))

        owners = db.session.execute(
            text(
                """SELECT a.id::text, coalesce(a.name, a.email, '<未知>') AS who, count(*) AS n
                   FROM user_memory um JOIN account a ON a.id=um.owner_account_id
                   WHERE um.status='active'
                   GROUP BY 1, 2 ORDER BY n DESC"""
            )
        ).fetchall()
        for oid, who, n in owners:
            print("  %-4s %-30s %d" % ("KEEP" if oid in keep_ids else "DROP", who, n))

        if not args.apply:
            print("\nDRY-RUN：加 --apply 执行（会同时删 Neo4j 节点）")
            return

        if drop:
            db.session.execute(
                text("DELETE FROM user_memory WHERE id::text = ANY(:ids)"),
                {"ids": [r[0] for r in drop]},
            )
            db.session.commit()
        print("pg_deleted=%d" % len(drop))

        driver = app.extensions.get("neo4j")
        if driver is None:
            from internal.extension.neo4j_extension import neo4j_driver as driver
        nids = [r[1] for r in drop if r[1]]
        if driver is not None and nids:
            deleted = 0
            with driver.session() as session:
                for i in range(0, len(nids), 500):
                    rec = session.run(
                        "MATCH (n:MemoryNode) WHERE n.node_id IN $ids "
                        "DETACH DELETE n RETURN count(*) AS n",
                        ids=nids[i : i + 500],
                    ).single()
                    deleted += int((rec or {}).get("n") or 0)
            print("neo4j_deleted=%d" % deleted)
        print(
            "active_left=%s"
            % db.session.execute(
                text("SELECT count(*) FROM user_memory WHERE status='active'")
            ).scalar()
        )


if __name__ == "__main__":
    main()
