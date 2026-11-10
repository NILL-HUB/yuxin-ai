"""列出仍在失败的查询，并给出每条失败的中间证据（问法/字面/向量各通道排名）。

目标 98% 时，失败只剩个位数，必须逐条看：是「候选池里根本没有」（写入侧没造出
能对上的锚点），还是「候选有但排到 top_k 外」（排序问题）。两类修法完全不同。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/analyze_failures.py \
        --queries-in /app/api/tmp/memory_eval/queries_realpath2.json --workers 3
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--top-k", type=int, default=12)
    ap.add_argument("--queries-in", required=True)
    ap.add_argument("--out", default=str(OUT_DIR / "failures.json"))
    args = ap.parse_args()

    frozen = json.loads(Path(args.queries_in).read_text(encoding="utf-8"))

    with app.app_context():
        from internal.extension.database_extension import db
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """SELECT um.id::text, um.owner_account_id::text, um.content,
                          um.memory_type, um.metadata
                   FROM user_memory um WHERE um.status='active'"""
            )
        ).fetchall()
    mem = {}
    for r in rows:
        md = r[4] if isinstance(r[4], dict) else {}
        mem[r[0]] = {
            "owner": r[1],
            "content": str(r[2] or ""),
            "type": str(r[3] or ""),
            "aliases": [str(x) for x in (md.get("aliases") or [])][:8],
            "questions": [str(x) for x in (md.get("questions") or [])][:8],
            "memory_point": str(md.get("memory_point") or ""),
        }
    items = [
        {**it, "owner": it.get("owner") or mem.get(it["memory_id"], {}).get("owner")}
        for it in frozen
        if mem.get(it["memory_id"])
    ]
    print("queries=%d" % len(items), flush=True)

    def work(it):
        with app.app_context():
            from internal.model.memory_models import RetrievalOptions
            from internal.service.memory.digest_manager import DigestManager
            from internal.service.memory.recall_policy import MemoryRecallPolicy
            from internal.service.memory.retriever import MemoryRetriever
            from app.http import asgi_app as a

            target = it["memory_id"]
            q, owner = it["query"], it["owner"]
            r = MemoryRetriever(digest_manager=a._get_service(DigestManager))
            p = MemoryRecallPolicy.build(q, owner)
            opts = RetrievalOptions(top_k=args.top_k, prefer_deep=True, view_names=list(p.views))
            coref = r._coref_queries(q, it.get("history"))
            prod = r.retrieve(q, owner, opts, plan=p, extra_queries=coref)
            ids = [str(x.memory_id) for x in prod]
            if target in ids:
                return None

            # 失败追踪：目标在各段的名次（-1 = 没出现）
            from internal.service.embeddings_service import EmbeddingsService

            effective = (coref[0] if coref else q) or q
            plan_eff = MemoryRecallPolicy.with_query(p, effective) if effective != q else p
            search_options = opts.model_copy(update={"top_k": max(args.top_k * 8, 200)})
            pool = r._system2_deep_search(effective, owner, search_options)
            pool_ids = [str(x.memory_id) for x in pool]
            reranked = r._maybe_rerank(effective, pool, owner)
            rr_ids = [str(x.memory_id) for x in reranked]
            gated = r.apply_recall_plan(plan_eff, reranked)
            gated_ids = [str(x.memory_id) for x in gated]

            qvec = a._get_service(EmbeddingsService).embeddings.embed_query(effective)
            qv = r._question_vector_recall(qvec, owner, 200, None, "hot_warm")
            qv_ids = [str(x.memory_id) for x in qv]
            detail = mem[target]
            return {
                "kind": it.get("kind", ""),
                "type": detail["type"],
                "query": q,
                "history": it.get("history") or [],
                "coref": coref,
                "effective": effective,
                "target_content": detail["content"],
                "target_questions": detail["questions"],
                "target_aliases": detail["aliases"],
                "target_point": detail["memory_point"],
                "rank_qvec": qv_ids.index(target) + 1 if target in qv_ids else -1,
                "rank_pool": pool_ids.index(target) + 1 if target in pool_ids else -1,
                "rank_rerank": rr_ids.index(target) + 1 if target in rr_ids else -1,
                "rank_gated": gated_ids.index(target) + 1 if target in gated_ids else -1,
                "pool_n": len(pool_ids),
                "prod_n": len(ids),
            }

    fails = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for fut in as_completed([pool.submit(work, it) for it in items]):
            res = fut.result()
            if res:
                fails.append(res)

    print("failures=%d/%d" % (len(fails), len(items)), flush=True)
    print("by_kind=%s" % dict(Counter(x["kind"] for x in fails)), flush=True)
    Path(args.out).write_text(json.dumps(fails, ensure_ascii=False, indent=2), encoding="utf-8")
    for x in sorted(fails, key=lambda y: y["kind"]):
        print(
            "[%s/%s] %s  (eff=%s)\n  target=%s\n  ranks: qvec=%s pool=%s rerank=%s gated=%s (pool_n=%s)\n  questions=%s"
            % (x["kind"], x["type"], x["query"], x["effective"],
               x["target_content"][:70],
               x["rank_qvec"], x["rank_pool"], x["rank_rerank"], x["rank_gated"],
               x["pool_n"], x["target_questions"][:4]),
            flush=True,
        )


if __name__ == "__main__":
    main()
