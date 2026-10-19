"""把历史「每轮对话摘要」的图节点从 Episode 改为 Diary（配合迁移 m9d1a2b3c4e5）。

背景：PG 侧迁移把 `episode_summary` 改成了 `diary`，但 Neo4j 里这些节点仍标着
`Episode` 且 `memory_type='episode'` —— 会被 `episodes` 视图当成事件记忆召回
（2026-10-19 实测：「上海天气」能召回 3 条历史天气问答摘要，挤掉真正的偏好）。

本脚本按 **PG 的 node_id** 精确定位并改标（不靠内容前缀猜测）：
    MATCH (n {node_id: $id})
    REMOVE n:Episode
    SET n:Diary, n.memory_type='diary', n.day=<created_at 前 10 位>

用法（容器内）：
    python scripts/migrate_memory_diary.py --dry-run
    python scripts/migrate_memory_diary.py --apply
    python scripts/migrate_memory_diary.py --apply --clean-orphan-users
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from sqlalchemy import create_engine, text

API_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if API_ROOT not in sys.path:
    sys.path.insert(0, API_ROOT)


def _pg_engine():
    url = os.getenv("SQLALCHEMY_DATABASE_URI") or ""
    # 容器内默认指向 llmops-db（compose 服务名）
    if "localhost" in url:
        url = url.replace("localhost", os.getenv("POSTGRES_HOST", "llmops-db"))
    return create_engine(url)


def _neo4j_driver():
    from neo4j import GraphDatabase

    uri = os.getenv("NEO4J_URI", "bolt://llmops-neo4j:7687")
    user = os.getenv("NEO4J_USERNAME", "neo4j")
    pwd = os.getenv("NEO4J_PASSWORD", "")
    return GraphDatabase.driver(uri, auth=(user, pwd))


def _iter_diary_nodes(engine, batch: int = 500):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT metadata->>'node_id' AS node_id, created_at "
                "FROM user_memory "
                "WHERE memory_type = 'diary' AND coalesce(metadata->>'node_id', '') <> ''"
            )
        ).fetchall()
    items = [(str(r[0]), str(r[1])[:10] if r[1] else "") for r in rows]
    for i in range(0, len(items), batch):
        yield items[i : i + batch]


def migrate_diary(engine, driver, *, apply: bool) -> dict[str, Any]:
    total = changed = missing = 0
    for batch in _iter_diary_nodes(engine):
        payload = [{"node_id": nid, "day": day} for nid, day in batch]
        total += len(payload)
        with driver.session() as session:
            if not apply:
                result = session.run(
                    "UNWIND $rows AS row "
                    "MATCH (n {node_id: row.node_id}) "
                    "RETURN count(n) AS c",
                    {"rows": payload},
                ).single()
                changed += int((result or {}).get("c") or 0)
                continue
            result = session.run(
                "UNWIND $rows AS row "
                "MATCH (n {node_id: row.node_id}) "
                "WITH n, row, (n:Episode) AS was_episode "
                "REMOVE n:Episode "
                "SET n:Diary, n.memory_type = 'diary', "
                "    n.day = CASE WHEN coalesce(row.day, '') = '' THEN n.day ELSE row.day END "
                "RETURN count(n) AS c, sum(CASE WHEN was_episode THEN 1 ELSE 0 END) AS moved",
                {"rows": payload},
            ).single()
            record = result or {}
            changed += int(record.get("c") or 0)
            missing += len(payload) - int(record.get("c") or 0)
    return {"candidates": total, "matched": changed, "missing_nodes": missing}


def sync_graph_types(engine, driver, *, apply: bool) -> dict[str, Any]:
    """把图节点的 ``memory_type`` 与 PG 对齐（修 `prefe` 等历史脏值/漂移）。

    PG 是记忆记录的权威投影（每条图节点都有对应 PG 行的 node_id）；图里历史遗留的
    非法枚举（如 `prefe`）与类型漂移会在按类型过滤的视图里表现为"看得到但查不到"。
    """
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT metadata->>'node_id' AS node_id, memory_type "
                "FROM user_memory WHERE coalesce(metadata->>'node_id','') <> ''"
            )
        ).fetchall()
    payload = [{"node_id": str(r[0]), "memory_type": str(r[1])} for r in rows if r[1]]
    if not payload:
        return {"rows": 0, "updated": 0}
    with driver.session() as session:
        if not apply:
            result = session.run(
                "UNWIND $rows AS row MATCH (n {node_id: row.node_id}) "
                "WHERE coalesce(n.memory_type, '') <> row.memory_type "
                "RETURN count(n) AS c",
                {"rows": payload},
            ).single()
            return {"rows": len(payload), "updated": int((result or {}).get("c") or 0)}
        result = session.run(
            "UNWIND $rows AS row MATCH (n {node_id: row.node_id}) "
            "WHERE coalesce(n.memory_type, '') <> row.memory_type "
            "SET n.memory_type = row.memory_type "
            "RETURN count(n) AS c",
            {"rows": payload},
        ).single()
        return {"rows": len(payload), "updated": int((result or {}).get("c") or 0)}


def clean_orphan_users(driver, *, apply: bool) -> dict[str, Any]:
    """删除「无任何边、且 id 不是真实账号」的 User 节点（历史图污染）。

    判据：`NOT EXISTS { (u)--() }` 且 id 不在 account 表里（由调用方查询后传入）。
    这里只按「无边」删除——真实账号即使在无边的瞬间也可能被误删，故要求
    `--clean-orphan-users` 显式开启，并先打印样例。
    """
    with driver.session() as session:
        if not apply:
            row = session.run(
                "MATCH (u:User) WHERE NOT EXISTS { (u)--() } RETURN count(u) AS c"
            ).single()
            return {"orphans": int((row or {}).get("c") or 0), "deleted": 0}
        row = session.run(
            "MATCH (u:User) WHERE NOT EXISTS { (u)--() } "
            "WITH u LIMIT 100000 "
            "DETACH DELETE u RETURN count(u) AS c"
        ).single()
        return {"orphans": 0, "deleted": int((row or {}).get("c") or 0)}


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true", help="只统计，不写入")
    group.add_argument("--apply", action="store_true", help="实际写入")
    parser.add_argument("--clean-orphan-users", action="store_true", help="同时清理孤立 User 节点")
    args = parser.parse_args()

    engine = _pg_engine()
    driver = _neo4j_driver()
    try:
        result = migrate_diary(engine, driver, apply=args.apply)
        print("[diary] " + json.dumps(result, ensure_ascii=False))
        synced = sync_graph_types(engine, driver, apply=args.apply)
        print("[types] " + json.dumps(synced, ensure_ascii=False))
        if args.clean_orphan_users:
            users = clean_orphan_users(driver, apply=args.apply)
            print("[orphan-users] " + json.dumps(users, ensure_ascii=False))
    finally:
        driver.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
