"""补记忆向量：对 active 且 embedding IS NULL 的非日记记忆批量生成 embedding。

背景（2026-11-06 实测）：全库 759 条记忆里 744 条无向量（98%），
695 条 active 缺向量；向量召回几乎完全失效，召回退化为纯 BM25，
「Python 后端框架」这类同义表达大量 deep_miss。

用法（容器内）：
    PYTHONPATH=/app/api python scripts/memory_eval/backfill_embeddings.py [--limit 200] [--dry-run]
"""

from __future__ import annotations

import argparse
import json

from app.http.app import app

BATCH = 16


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.service.embeddings_service import EmbeddingsService
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """
                SELECT id, content
                FROM user_memory
                WHERE embedding IS NULL
                  AND status = 'active'
                  AND memory_type <> 'diary'
                  AND content IS NOT NULL
                  AND content <> ''
                ORDER BY created_at
                LIMIT :n
                """
            ),
            {"n": args.limit},
        ).fetchall()
        print(f"missing embeddings: {len(rows)}", flush=True)
        if not rows or args.dry_run:
            return

        svc = a._get_service(EmbeddingsService)
        done = 0
        failed = 0
        for start in range(0, len(rows), BATCH):
            batch = rows[start : start + BATCH]
            texts = [str(r[1]) for r in batch]
            try:
                vectors = svc.embeddings.embed_documents(texts)
            except Exception as exc:  # noqa: BLE001
                print(f"batch {start} embed failed: {exc}", flush=True)
                failed += len(batch)
                continue
            for (mem_id, _content), vec in zip(batch, vectors):
                try:
                    db.session.execute(
                        text(
                            "UPDATE user_memory SET embedding = CAST(:v AS vector) "
                            "WHERE id = :id"
                        ),
                        {"v": json.dumps(vec), "id": mem_id},
                    )
                    done += 1
                except Exception as exc:  # noqa: BLE001
                    print(f"update {mem_id} failed: {exc}", flush=True)
                    failed += 1
            db.session.commit()
            print(f"progress {min(start + BATCH, len(rows))}/{len(rows)}", flush=True)

        print(f"done={done} failed={failed}")


if __name__ == "__main__":
    main()
