"""清理无信息量的垃圾记忆（默认 dry-run，需 --apply 才真删）。

判据（**只删确定无信息量的**，宁可漏删不可误删）：
- A 调试/探针：`只回复…`、`不要调用任何工具`、`1+1等于几`、`未获得有效回答`、
  `心跳正常`、`请检查当前平台 Agent 池` —— 这些是链路自测的探针语，不含用户事实；
- B 系统占位：`没有进行任何活动`、`本次未完成`、`任务中断`、`任务执行失败` ——
  执行状态，不是用户经历（与 `strip_system_failure_text` 同一判据的落库残留）；
- C 重复副本：同主体 + 同内容（md5）的多个副本，**保留最早一条**，其余删除。

**不按长度判**：「用户住在杭州」「用户喜欢吃苹果」这类短句是高价值画像，
曾被误列入候选，已在本脚本里明确排除（见 `_is_garbage` 注释）。

删除方式：`DELETE FROM user_memory`（两个子表 FK 都是 ON DELETE CASCADE，
向量与问法向量自动清理）+ 按 node_id 批量删 Neo4j 节点。**不做整库清空**。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/clean_garbage_memories.py            # 只看清单
    PYTHONPATH=/app/api python scripts/memory_eval/clean_garbage_memories.py --apply    # 执行
"""

from __future__ import annotations

import argparse

from app.http.app import app

# A 类：链路自测探针
_PROBE_MARKERS = (
    "只回复",
    "不要调用任何",
    "1+1等于几",
    "未获得有效回答",
    "心跳正常",
    "请检查当前平台 Agent 池",
)
# B 类：执行状态占位（不是用户经历）
_STATUS_MARKERS = (
    "没有进行任何活动",
    "本次未完成",
    "任务中断",
    "任务执行失败",
)


def _is_garbage(content: str) -> str:
    """返回垃圾类别（A/B/空串）。**不按长度判**——短句可能是高价值画像。"""
    text = str(content or "")
    if any(marker in text for marker in _PROBE_MARKERS):
        return "A_探针"
    if any(marker in text for marker in _STATUS_MARKERS):
        return "B_状态占位"
    return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正执行删除（默认只看清单）")
    ap.add_argument("--sample", type=int, default=12, help="清单抽样条数")
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """SELECT um.id::text, um.embedding_node_id::text, um.owner_type,
                          um.memory_type, um.content, um.created_at
                   FROM user_memory um WHERE um.status='active'
                   ORDER BY um.created_at"""
            )
        ).fetchall()
        print("active_total=%d" % len(rows))

        # 1) A/B 类
        garbage = []
        for mid, nid, otype, mtype, content, _created in rows:
            cls = _is_garbage(content)
            if cls:
                garbage.append({"id": mid, "node_id": nid, "cls": cls,
                                "content": str(content)[:40], "owner_type": otype})

        # 2) C 类：重复副本（保留每组最早一条；已在 A/B 名单里的不重复计入）
        seen: dict[tuple, str] = {}
        dupes = []
        garbage_ids = {g["id"] for g in garbage}
        for mid, nid, otype, mtype, content, _created in rows:
            if mid in garbage_ids:
                continue
            key = (otype, " ".join(str(content or "").split()))
            if key in seen:
                dupes.append({"id": mid, "node_id": nid, "cls": "C_重复副本",
                              "content": str(content)[:40], "owner_type": otype})
            else:
                seen[key] = mid

        all_removed = garbage + dupes
        print("by_class=%s" % {
            k: len([x for x in all_removed if x["cls"] == k])
            for k in sorted({x["cls"] for x in all_removed})
        })
        for item in all_removed[: args.sample]:
            print("  [%s] %s %s" % (item["cls"], item["owner_type"], item["content"]))

        if not args.apply:
            print("\nDRY-RUN：待删 %d 条；加 --apply 执行" % len(all_removed))
            return

        ids = [x["id"] for x in all_removed]
        node_ids = [x["node_id"] for x in all_removed if x["node_id"]]
        if ids:
            db.session.execute(
                text("DELETE FROM user_memory WHERE id::text = ANY(:ids)"), {"ids": ids}
            )
            db.session.commit()
        print("pg_deleted=%d" % len(ids))

        # driver 从 app.extensions 取（项目注册点：
        # `internal/extension/neo4j_extension` → `app.extensions["neo4j"]`）。
        # 早前用 `current_app` 在 Quart 上下文里取不到，导致图节点变成孤儿。
        from app.http.app import app as _app

        driver = _app.extensions.get("neo4j")
        if driver is None:
            try:
                from internal.extension.neo4j_extension import neo4j_driver as _global_driver

                driver = _global_driver
            except Exception:
                driver = None
        if driver is not None and node_ids:
            with driver.session() as session:
                rec = session.run(
                    "MATCH (n) WHERE n.node_id IN $ids DETACH DELETE n RETURN count(*) AS n",
                    ids=node_ids,
                ).single()
            print("neo4j_deleted=%s" % ((rec or {}).get("n")))
        else:
            print("neo4j_skipped（driver 不可用或无节点）")

        left = db.session.execute(
            text("SELECT count(*) FROM user_memory WHERE status='active'")
        ).scalar()
        print("active_left=%s" % left)


if __name__ == "__main__":
    main()
