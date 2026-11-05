"""一次性归一化旧记忆数据（2026-11-05 脑启发架构）。

背景：新架构要求 Diary 具备 digest_kind/period_start/period_end，Episode 具备
importance/retention，PG 投影具备 storage_tier。历史数据缺失这些字段时会出现
「同一机制两套缺省」——例如旧摘要没有 digest_kind，会被当成 raw 30 天清掉；
旧 cold 节点投影没有 storage_tier，会在向量召回里当作 hot 漏回来。

规则（不做整库重置）：
1. **删除不兼容的旧摘要**：Diary 无 digest_kind 且（source=system_observation 或
   content 以 "- " 开头）——旧版把多天流水压成一条，无法映射到 raw/daily/weekly/monthly。
2. **回填兼容旧流水**：其余 Diary → digest_kind=raw、period_start/end=day、retention=normal。
3. **回填 Episode**：importance=normal、retention=normal（已有值不覆盖）。
4. **同步 PG 投影**：从图节点回填 digest_kind/period/importance/retention/storage_tier/
   salience_score；删除第 1 步节点的投影行。
5. 全程 `--dry-run` 默认，必须显式 `--apply` 才写入；输出每步计数。

用法（容器内）：
    python scripts/memory_normalize_legacy.py --dry-run
    python scripts/memory_normalize_legacy.py --apply
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.http.app import app
from internal.extension.database_extension import db
from internal.extension.neo4j_extension import get_driver

logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
logger = logging.getLogger("memory_normalize")
logger.setLevel(logging.INFO)

LEGACY_DIGEST_WHERE = """
  n:Diary
  AND n.digest_kind IS NULL
  AND (coalesce(n.source, '') = 'system_observation' OR n.content STARTS WITH '- ')
"""


def _graph_rows(driver, cypher: str, **params):
    with driver.session() as session:
        return session.run(cypher, **params).data()


def _apply_cypher(driver, cypher: str, **params):
    with driver.session() as session:
        return session.run(cypher, **params).consume()


def _delete_legacy_digests(driver, apply: bool) -> list[str]:
    rows = _graph_rows(
        driver,
        f"MATCH (n) WHERE {LEGACY_DIGEST_WHERE} RETURN n.node_id AS node_id",
    )
    ids = [str(r["node_id"]) for r in rows if r.get("node_id")]
    logger.info("旧摘要（不兼容）: %d 条", len(ids))
    if apply and ids:
        _apply_cypher(
            driver,
            """
            UNWIND $ids AS id
            MATCH (n:Diary {node_id: id})
            DETACH DELETE n
            """,
            ids=ids,
        )
        logger.info("已删除旧摘要节点: %d", len(ids))
    return ids


def _normalize_graph(driver, apply: bool) -> None:
    diary_rows = _graph_rows(
        driver,
        """
        MATCH (n:Diary)
        WHERE n.digest_kind IS NULL
        RETURN n.node_id AS node_id,
               coalesce(n.day, substring(toString(n.created_at), 0, 10)) AS day
        """,
    )
    logger.info("待回填 raw 日记: %d", len(diary_rows))
    if apply and diary_rows:
        _apply_cypher(
            driver,
            """
            UNWIND $rows AS row
            MATCH (n:Diary {node_id: row.node_id})
            SET n.digest_kind = coalesce(n.digest_kind, 'raw'),
                n.day = coalesce(n.day, row.day),
                n.period_start = coalesce(n.period_start, n.day, row.day),
                n.period_end = coalesce(n.period_end, n.day, row.day),
                n.retention = coalesce(n.retention, 'normal')
            """,
            rows=diary_rows,
        )

    episode_rows = _graph_rows(
        driver,
        """
        MATCH (n:Episode)
        WHERE n.importance IS NULL OR n.retention IS NULL
        RETURN n.node_id AS node_id
        """,
    )
    logger.info("待回填 Episode 字段: %d", len(episode_rows))
    if apply and episode_rows:
        _apply_cypher(
            driver,
            """
            UNWIND $ids AS id
            MATCH (n:Episode {node_id: id})
            SET n.importance = coalesce(n.importance, 'normal'),
                n.retention = coalesce(n.retention, 'normal')
            """,
            ids=[str(r["node_id"]) for r in episode_rows if r.get("node_id")],
        )


def _graph_projection_map(driver) -> dict[str, dict]:
    rows = _graph_rows(
        driver,
        """
        MATCH (n:MemoryNode)
        WHERE (n:Diary OR n:Episode) AND n.node_id IS NOT NULL
        RETURN n.node_id AS node_id,
               labels(n) AS labels,
               coalesce(n.digest_kind, '') AS digest_kind,
               coalesce(n.period_start, '') AS period_start,
               coalesce(n.period_end, '') AS period_end,
               coalesce(n.importance, 'normal') AS importance,
               coalesce(n.retention, 'normal') AS retention,
               coalesce(n.storage_tier, 'hot') AS storage_tier,
               coalesce(n.salience_score, 0.0) AS salience_score
        """,
    )
    return {str(r["node_id"]): r for r in rows if r.get("node_id")}


def _sync_projection(driver, deleted_ids: list[str], apply: bool) -> None:
    from sqlalchemy import text

    projection = _graph_projection_map(driver)
    rows = db.session.execute(
        text(
            "SELECT id, embedding_node_id, memory_type, metadata "
            "FROM user_memory WHERE embedding_node_id IS NOT NULL AND embedding_node_id <> ''"
        )
    ).all()

    deleted = set(deleted_ids)
    patch_rows: list[tuple[str, dict]] = []
    delete_ids: list[str] = []
    for row in rows:
        row_id, node_id, memory_type, metadata = row
        node_id = str(node_id)
        if node_id in deleted:
            delete_ids.append(str(row_id))
            continue
        info = projection.get(node_id)
        if info is None:
            continue
        patch: dict = {"storage_tier": info["storage_tier"]}
        if memory_type == "diary":
            patch.update(
                {
                    "digest_kind": info["digest_kind"] or "raw",
                    "period_start": info["period_start"],
                    "period_end": info["period_end"],
                    "retention": info["retention"],
                }
            )
        else:
            patch.update(
                {
                    "importance": info["importance"],
                    "retention": info["retention"],
                }
            )
        if float(info.get("salience_score") or 0.0) > 0:
            patch["salience_score"] = float(info["salience_score"])
        existing = metadata or {}
        if any(existing.get(k) != v for k, v in patch.items()):
            patch_rows.append((str(row_id), patch))

    logger.info(
        "PG 投影: 待删除 %d，待回填 %d（共扫描 %d）",
        len(delete_ids),
        len(patch_rows),
        len(rows),
    )
    if not apply:
        return

    if delete_ids:
        db.session.execute(
            text("DELETE FROM user_memory WHERE id = ANY(CAST(:ids AS uuid[]))"),
            {"ids": delete_ids},
        )
    for row_id, patch in patch_rows:
        db.session.execute(
            text(
                "UPDATE user_memory "
                "SET metadata = coalesce(metadata, '{}'::jsonb) || CAST(:patch AS jsonb) "
                "WHERE id = CAST(:id AS uuid)"
            ),
            {"id": row_id, "patch": json.dumps(patch, ensure_ascii=False)},
        )
    db.session.commit()
    logger.info("PG 投影已写入")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="实际写入（默认 dry-run）")
    parser.add_argument("--dry-run", action="store_true", help="只审计不写入（默认行为）")
    args = parser.parse_args()

    with app.app_context():
        driver = get_driver()
        if driver is None:
            logger.error("Neo4j 不可用，无法归一化")
            return 1
        logger.info("模式: %s", "APPLY" if args.apply else "DRY-RUN")
        deleted_ids = _delete_legacy_digests(driver, args.apply)
        _normalize_graph(driver, args.apply)
        _sync_projection(driver, deleted_ids, args.apply)
        logger.info("完成时间: %s", datetime.now(UTC).isoformat())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
