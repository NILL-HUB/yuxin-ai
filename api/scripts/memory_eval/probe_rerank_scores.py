"""打印失败案例在 rerank 后的分数分布，判断是「rerank 失败」还是「阈值太高」。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/probe_rerank_scores.py
"""

from __future__ import annotations

import json
from pathlib import Path

from app.http.app import app

Q = [
    ("这样搭配着行吗", None),
    ("老师带几个娃每天能出去玩多久", None),
    ("住哪儿更省钱？", None),
    ("最近最要紧的事顺吗？", None),
]


def main() -> None:
    frozen = json.loads(
        Path("/app/api/tmp/memory_eval/queries_realpath2.json").read_text(encoding="utf-8")
    )
    by_q = {x["query"]: x for x in frozen}
    with app.app_context():
        from app.http import asgi_app as a
        from internal.model.memory_models import RetrievalOptions
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever
        from internal.service.embeddings_service import EmbeddingsService
        from internal.extension.database_extension import db
        from sqlalchemy import text

        rows = db.session.execute(
            text("""SELECT um.id::text, um.owner_account_id::text FROM user_memory um
                    WHERE um.status='active'""")
        ).fetchall()
        owner_by_mem = {r[0]: r[1] for r in rows}

        dm = a._get_service(DigestManager)
        emb = a._get_service(EmbeddingsService).embeddings
        for q, _ in Q:
            it = by_q.get(q) or {}
            owner = it.get("owner") or owner_by_mem.get(it.get("memory_id", "")) or ""
            if not owner:
                print("SKIP", q)
                continue
            r = MemoryRetriever(digest_manager=dm)
            p = MemoryRecallPolicy.build(q, owner)
            opts = RetrievalOptions(top_k=12, prefer_deep=True, view_names=list(p.views))
            plan_eff = MemoryRecallPolicy.with_query(p, q) if q != q else p
            so = opts.model_copy(update={"top_k": 200})
            pool = r._system2_deep_search(q, owner, so)
            rr = r._maybe_rerank(q, pool, owner)
            scores = [
                float((getattr(x, "metadata", None) or {}).get("rerank_score") or 0.0)
                for x in rr
            ]
            gated = r.apply_recall_plan(plan_eff, rr)
            print("\n=== %s  pool=%d gated=%d" % (q, len(rr), len(gated)))
            print("top12 rerank_score:", [round(s, 6) for s in scores[:12]])
            print("zeros=%d / %d" % (sum(1 for s in scores if s <= 0), len(scores)))
            target = it.get("memory_id", "")
            ids = [str(x.memory_id) for x in rr]
            if target in ids:
                i = ids.index(target)
                print("target rank=%d rerank_score=%.8f" % (i + 1, scores[i]))


if __name__ == "__main__":
    main()
