"""补抽实体：对没有 CONTAINS 边的 active Episode 重新抽取实体并建边。

背景（2026-11-07 体检）：72% 的 active Episode 没有实体边——因为记忆抽取
绑定的 provider（commandcode）无 key、降级到同样无 key 的 SiliconFlow，
LLM 调用全部失败、实体抽取静默返回空。绑定修复后，补抽存量。
"""

from __future__ import annotations

import time
from pathlib import Path

from app.http.app import app

LIMIT = 200


def main() -> None:
    with app.app_context():
        from internal.extension.neo4j_extension import neo4j_driver
        from internal.service.memory.entity_extractor import MemoryEntityExtractor

        ee = MemoryEntityExtractor()
        with neo4j_driver.session() as s:
            rows = s.run(
                """
                MATCH (e:Episode)
                WHERE e.is_active <> false
                  AND e.content IS NOT NULL
                  AND NOT EXISTS((e)-[:CONTAINS]->(:Entity))
                RETURN e.node_id AS node_id, e.user_id AS user_id,
                       coalesce(e.summary, e.content) AS text
                LIMIT $n
                """,
                n=LIMIT,
            ).data()
        print(f"episodes without entities: {len(rows)}", flush=True)

        ok = 0
        ents_total = 0
        for idx, row in enumerate(rows, 1):
            text = str(row.get("text") or "")[:800]
            if not text.strip():
                continue
            try:
                ents, _rels = ee.extract_entities_and_relations(text)
            except Exception:
                ents = []
            if not ents:
                print(f"[{idx}/{len(rows)}] no entities: {text[:30]!r}", flush=True)
                continue
            try:
                with neo4j_driver.session() as s:
                    for ent in ents[:12]:
                        name = str(ent.get("name") or "").strip()
                        if not name:
                            continue
                        s.run(
                            """
                            MATCH (e:Episode {node_id: $nid})
                            MERGE (en:Entity {name: $name, user_id: $uid})
                            SET en.type = coalesce($etype, en.type),
                                en.summary = coalesce($summary, en.summary)
                            MERGE (e)-[:CONTAINS]->(en)
                            """,
                            nid=row["node_id"],
                            name=name,
                            uid=row.get("user_id") or "",
                            etype=str(ent.get("type") or ""),
                            summary=str(ent.get("summary") or "")[:80],
                        )
                        ents_total += 1
                ok += 1
            except Exception as exc:
                print(f"[{idx}] write failed: {exc}", flush=True)
            if idx % 10 == 0:
                print(f"progress {idx}/{len(rows)} ok={ok} ents={ents_total}", flush=True)
            time.sleep(0.1)

        print(f"\ndone: episodes={ok} entities={ents_total}")


if __name__ == "__main__":
    main()
