"""Step 1a 原型：把生产召回分支接进「分片 + 片内配额」，看是否优于同池大小的扁平检索。

对比（同一批查询、同一 rerank）：
- ``flat40``  ：生产 `_system2_deep_search(top_k=40)`（现行）
- ``flat100`` ：生产分支扩到 100 条
- ``type@N``  ：按记忆类型分 5 片，每片 vector+BM25 各取 N 条，并集后 rerank

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/shard_branch_ab.py --queries 40 --per-shard 20
"""

from __future__ import annotations

import argparse
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
EMAIL = "synth_scale@synth.local"
TYPES = ("preference", "identity", "habit", "goal", "episode")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", type=int, default=40)
    ap.add_argument("--per-shard", default="8,20,40")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=str(OUT_DIR / "shard_branch_ab.json"))
    args = ap.parse_args()
    t0 = time.perf_counter()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.model.memory_models import RetrievalOptions
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.reranker import MemoryReranker
        from internal.service.memory.retriever import MemoryRetriever
        from sqlalchemy import text

        dm = a._get_service(DigestManager)
        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        reranker = MemoryReranker(timeout_seconds=20)

        owner = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": EMAIL}
        ).scalar()
        rows = db.session.execute(
            text(
                """SELECT id::text, content FROM user_memory
                   WHERE owner_account_id::text=:o AND status='active'"""
            ),
            {"o": owner},
        ).fetchall()
        ids = [x[0] for x in rows]
        contents = [str(x[1]) for x in rows]
        print("corpus=%d" % len(ids), flush=True)

        rng = random.Random(20261108)
        sample = rng.sample(range(len(ids)), min(args.queries, len(ids)))
        q_prompt = "为这条记忆生成 1 个用户可能问的问题（15 字内、口语化、不复述原词），只输出问题本身："

        def gen(idx):
            try:
                q = str(llm.invoke(q_prompt + contents[idx]).content).strip()[:40]
            except Exception:
                return None
            return {"idx": idx, "query": q} if q else None

        cases = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(gen, i) for i in sample]):
                item = fut.result()
                if item:
                    cases.append(item)
        print("queries=%d (%.1fs)" % (len(cases), time.perf_counter() - t0), flush=True)

        def rerank_top5(cand_ids, q):
            items = []
            by_id = dict(zip(ids, contents))
            for i in cand_ids:
                obj = type("X", (), {})()
                obj.content = by_id[i][:1000]
                obj.score = 0.0
                obj.metadata = {}
                obj.memory_id = i
                items.append(obj)
            return {x.memory_id for x in reranker.rerank(q, items)[:5]}

        def work(case):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                q = case["query"]
                target = ids[case["idx"]]
                plan = MemoryRecallPolicy.build(q, owner)
                vf_full = r._resolve_view_filter(list(plan.views))
                emb = r._embed_query(q)
                row = {"query": q}

                for flat_k in (40, 100):
                    opt = RetrievalOptions(
                        top_k=flat_k, prefer_deep=True, view_names=list(plan.views)
                    )
                    res = r._system2_deep_search(q, owner, opt)
                    row["flat%d" % flat_k] = target in rerank_top5(
                        [str(x.memory_id) for x in res], q
                    )

                for per in [int(x) for x in args.per_shard.split(",")]:
                    cand = []
                    for mtype in TYPES:
                        vf = ({mtype}, {mtype}, {mtype})
                        if emb:
                            cand += [
                                str(x.memory_id)
                                for x in r._vector_recall(emb, owner, per, vf, None, "hot_warm")
                            ]
                        cand += [
                            str(x.memory_id)
                            for x in r._tkg_recall(q, owner, per, vf, None, "hot_warm")
                        ]
                    seen, uniq = set(), []
                    for i in cand:
                        if i not in seen:
                            seen.add(i)
                            uniq.append(i)
                    row["type@%d" % per] = target in rerank_top5(uniq, q)
                    row["type@%d_pool" % per] = len(uniq)
                return row

        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, c) for c in cases]):
                results.append(fut.result())
        wall = round(time.perf_counter() - t0, 1)

        n = max(len(results), 1)
        keys = [k for k in results[0] if not k.endswith("_pool")]
        summary = {
            "corpus": len(ids),
            "n": len(results),
            "wall_seconds": wall,
            "rates": {k: round(sum(1 for x in results if x[k]) / n * 100, 1) for k in keys},
            "avg_pool": {
                k: round(sum(x.get(k + "_pool", 0) for x in results) / n, 1)
                for k in keys
                if k + "_pool" in results[0]
            },
            "rows": results,
        }
        Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
