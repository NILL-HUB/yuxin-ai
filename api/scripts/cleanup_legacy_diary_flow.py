"""一次性清理：旧格式日记里的**助手侧生成内容**。

## 背景（2026-11-15 NILL 实测）

`_write_diary` 曾把「用户：query；助手：answer」整段写进日记。助手回答是**生成结果**、
不属于用户事实——用户问「现在几点了」、助手答「14:37」，这条流水被召回后模型就说
「我记得你提过 14:37」，答非所问。写入侧已改为只记 `用户问过：{query}`
（`MemoryWriteService._write_diary`），但历史行仍在库里。

## 干跑后发现：绝大多数不是垃圾，必须区别对待（2026-11-16）

库里 118 条旧格式行里：

| 类别 | 条数 | 用户侧内容 | 助手侧 | 处置 |
|---|---|---|---|---|
| 功能测试 query | 26 | 「帮我截个屏看看」「现在几点了」「这里有只兔子」 | 长篇回答（屏幕描述/时间/代码） | **软删** |
| 真实生活日记 | 92 | 「昨天在菜市场买了排骨…」「家里的猫又把沙发抓坏了」 | 一句复述+评论（「娃很捧场」） | **只去助手侧**，内容保留 |

如果按「含助手：就删」一刀切，会丢掉用户几乎全部生活记忆——这是本脚本初版差点
犯的错，因此判据改成**按用户侧语义分类**，而不是按格式。

## 判据

- 删除：用户侧是一条**功能测试 query**（显式列举在 `_TEST_QUERY_PATTERNS`，不泛化猜测）；
- 归一：其余 `用户：X…助手：Y` → `用户提到：X`（截断到 `助手：` 之前，去尾部分号）。

**不动**：`habit` / `preference` / `goal` / `identity` / `secret` / `capability` / `episode`，
以及新格式（`用户问过：…` / `用户提到：…`）和手工写入的日记。

## 可回滚

先导出备份 JSON（含 id / embedding_node_id / 原文前 100 字）再改；删除是软删
（PG `status='deprecated'` + Neo4j 节点 `status='deprecated'`——读路径与图谱查询都过滤状态）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/cleanup_legacy_diary_flow.py           # dry-run
    PYTHONPATH=/app/api python scripts/cleanup_legacy_diary_flow.py --apply   # 执行
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime

from app.http.app import app

#: 用户侧是**功能测试 query** 的日记（做 UI / 记忆验证时打出来的）。
#: 显式列举而不是用「短 query」之类泛化规则——避免误删真实提问。
_TEST_QUERY_PATTERNS: tuple[str, ...] = (
    "用户：帮我截屏%",
    "用户：直接截屏%",
    "用户：现在几点%",
    "用户：这里有只兔子%",
    "用户：帮我写个快速排序%",
    "用户：帮我看看桌面上的文件%",
    "用户：你好%",
)

_BASE = (
    "memory_type = 'diary' AND status = 'active' "
    "AND content LIKE '用户：%' AND content LIKE '%助手：%'"
)


def _test_cond() -> str:
    return " OR ".join(f"content LIKE '{p}'" for p in _TEST_QUERY_PATTERNS)


_DELETE_SQL = f"""
UPDATE user_memory
SET status = 'deprecated', updated_at = now()
WHERE {_BASE} AND ({_test_cond()})
"""

#: 归一：截断到第一个 `助手：` 之前 → 去尾部分号/空白 → 前缀 `用户：` 改成 `用户提到：`
_NORMALIZE_SQL = f"""
UPDATE user_memory
SET content = regexp_replace(
        regexp_replace(
            left(content, strpos(content, '助手：') - 1),
            '[；;[:space:]]+$', ''
        ),
        '^用户：', '用户提到：'
    ),
    updated_at = now()
WHERE {_BASE} AND NOT ({_test_cond()})
"""

_SELECT_DELETE = f"""
SELECT id::text, left(content, 80) AS preview
FROM user_memory WHERE {_BASE} AND ({_test_cond()}) ORDER BY created_at
"""

_SELECT_NORMALIZE = f"""
SELECT id::text, left(content, 70) AS before,
       left(
         regexp_replace(
           regexp_replace(left(content, strpos(content, '助手：') - 1), '[；;[:space:]]+$', ''),
           '^用户：', '用户提到：'
         ), 70
       ) AS after
FROM user_memory WHERE {_BASE} AND NOT ({_test_cond()}) ORDER BY created_at
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="实际执行（默认只 dry-run）")
    ap.add_argument("--backup", default="/app/api/tmp/legacy_diary_flow_backup.json")
    ap.add_argument(
        "--purge-since",
        default="",
        help="额外按时间窗清理该日期起的 diary（仅用于清理集中测试期产生的流水，需显式指定）",
    )
    args = ap.parse_args()

    with app.app_context():
        from internal.extension.database_extension import db
        from sqlalchemy import text

        to_delete = db.session.execute(text(_SELECT_DELETE)).fetchall()
        to_normalize = db.session.execute(text(_SELECT_NORMALIZE)).fetchall()
        print(f"delete_rows={len(to_delete)}  normalize_rows={len(to_normalize)}")
        for r in to_delete[:5]:
            print("  del :", str(r[1]).replace("\n", " | ")[:80])
        for r in to_normalize[:5]:
            print("  norm:", str(r[2]).replace("\n", " | ")[:80])

        if not to_delete and not to_normalize and not args.purge_since:
            print("nothing_to_do")
            return
        if not args.apply:
            if args.purge_since:
                n = db.session.execute(
                    text(
                        "SELECT count(*) FROM user_memory WHERE memory_type='diary' "
                        "AND status='active' AND created_at >= :since"
                    ),
                    {"since": args.purge_since},
                ).scalar()
                print(f"window_rows={n} since={args.purge_since}")
            print("dry-run: 加 --apply 才会修改")
            return

        # 1. 备份（含 embedding_node_id，便于图侧回滚）
        backup_rows = db.session.execute(
            text(
                "SELECT id::text, embedding_node_id, left(content, 100) FROM user_memory "
                f"WHERE {_BASE}"
            )
        ).fetchall()
        payload = {
            "created_at": datetime.now(UTC).isoformat(),
            "rows": [
                {"id": r[0], "embedding_node_id": r[1], "preview": str(r[2])}
                for r in backup_rows
            ],
        }
        os.makedirs(os.path.dirname(args.backup), exist_ok=True)
        # 文件名带时间戳：重复执行时不能覆盖上一次的备份（2026-11-16 踩过：
        # 第二次 --apply 把第一次的 118 行备份覆盖成空 rows）
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        args.backup = args.backup.replace(".json", f"_{stamp}.json")
        with open(args.backup, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"backup_written={args.backup} rows={len(payload['rows'])}")

        # 2. PG：删测试流水 + 归一真实日记
        deleted = db.session.execute(text(_DELETE_SQL))
        normalized = db.session.execute(text(_NORMALIZE_SQL))
        db.session.commit()
        print(f"pg_deprecated={deleted.rowcount}  normalized={normalized.rowcount}")

        # 2b. 测试期时间窗清理（显式指定 --purge-since 才执行）
        if args.purge_since:
            # 先把窗口内的行完整导出（含 embedding_node_id），否则软删后无回滚依据
            win_rows = db.session.execute(
                text(
                    "SELECT id::text, embedding_node_id, content FROM user_memory "
                    "WHERE memory_type='diary' AND status='active' AND created_at >= :since"
                ),
                {"since": args.purge_since},
            ).fetchall()
            win_backup = args.backup.replace(".json", f"_window_{args.purge_since}.json")
            with open(win_backup, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "created_at": datetime.now(UTC).isoformat(),
                        "since": args.purge_since,
                        "rows": [
                            {"id": r[0], "embedding_node_id": r[1], "content": r[2]}
                            for r in win_rows
                        ],
                    },
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
            print(f"window_backup={win_backup} rows={len(win_rows)}")
            window = db.session.execute(
                text(
                    "UPDATE user_memory SET status='deprecated', updated_at=now() "
                    "WHERE memory_type='diary' AND status='active' AND created_at >= :since"
                ),
                {"since": args.purge_since},
            )
            db.session.commit()
            print(f"pg_deprecated_window={window.rowcount} since={args.purge_since}")
            # 窗口行同样要废弃图节点，否则 DiaryTimeline 仍会读出来
            win_nodes = [
                r[0]
                for r in win_rows
                if r[1]
            ]
            if win_nodes:
                try:
                    from neo4j import GraphDatabase

                    _d = GraphDatabase.driver(
                        os.getenv("NEO4J_URI", "bolt://llmops-neo4j:7687"),
                        auth=(os.getenv("NEO4J_USER", "neo4j"), os.getenv("NEO4J_PASSWORD", "")),
                    )
                    try:
                        with _d.session() as _s:
                            rec = _s.run(
                                "MATCH (d:Diary) WHERE d.id IN $ids "
                                "SET d.status='deprecated', d.is_active=false "
                                "RETURN count(d) AS n",
                                ids=[str(x) for x in win_nodes],
                            ).single()
                        print(f"neo4j_window_deprecated={rec['n'] if rec else 0}")
                    finally:
                        _d.close()
                except Exception as exc:  # noqa: BLE001
                    print(f"neo4j_window_failed={type(exc).__name__}: {exc}")

        # 2c. 归一行的**图节点 content 必须同步**：DiaryTimeline 从 Neo4j 读
        # `d.content`，只改 PG 会出现「库里干净了、召回仍是旧文本」（2026-11-16 实测踩到）。
        try:
            from neo4j import GraphDatabase

            normalized_rows = db.session.execute(
                text(
                    "SELECT embedding_node_id, content FROM user_memory "
                    "WHERE memory_type='diary' AND status='active' "
                    "AND content LIKE '用户提到：%' AND embedding_node_id IS NOT NULL"
                )
            ).fetchall()
            if normalized_rows:
                _drv = GraphDatabase.driver(
                    os.getenv("NEO4J_URI", "bolt://llmops-neo4j:7687"),
                    auth=(os.getenv("NEO4J_USER", "neo4j"), os.getenv("NEO4J_PASSWORD", "")),
                )
                try:
                    with _drv.session() as _s:
                        for _nid, _content in normalized_rows:
                            _s.run(
                                "MATCH (d:Diary) WHERE d.id = $id SET d.content = $c",
                                id=str(_nid),
                                c=str(_content),
                            )
                    print(f"neo4j_content_synced={len(normalized_rows)}")
                finally:
                    _drv.close()
        except Exception as exc:  # noqa: BLE001 - 图不可用时如实报告
            print(f"neo4j_content_sync_failed={type(exc).__name__}: {exc}")

        # 3. Neo4j：只处理被删行对应节点（归一的行节点仍有效，不碰）
        id_to_node = {
            r["id"]: r["embedding_node_id"]
            for r in payload["rows"]
            if r.get("id") and r.get("embedding_node_id")
        }
        node_ids = [id_to_node[r[0]] for r in to_delete if r[0] in id_to_node]
        if not node_ids:
            print("neo4j_skipped=no_node_ids")
            return
        try:
            from neo4j import GraphDatabase

            driver = GraphDatabase.driver(
                os.getenv("NEO4J_URI", "bolt://llmops-neo4j:7687"),
                auth=(os.getenv("NEO4J_USER", "neo4j"), os.getenv("NEO4J_PASSWORD", "")),
            )
            with driver.session() as session:
                rec = session.run(
                    "MATCH (n) WHERE n.id IN $ids SET n.status = 'deprecated' "
                    "RETURN count(n) AS n",
                    ids=node_ids,
                ).single()
                print(f"neo4j_deprecated={rec['n'] if rec else 0}")
            driver.close()
        except Exception as exc:  # noqa: BLE001 - 图不可用时如实报告，PG 已生效
            print(f"neo4j_failed={type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
