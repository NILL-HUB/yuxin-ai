"""规模下 rerank 判别力对比：bge-reranker-v2-m3 vs Qwen3-Reranker-8B（并行分批）。

背景（2026-11-08）：269 条记忆时池内召回@100 = 42.5%，但 bge 取 top-5 只剩 12.5%——
怀疑是「模型判别力」而非「候选生成」。用户指出：模型调用可以并行，不该被单次时长限制。
因此本脚本把 Qwen3-8B 的候选池**切成 10 条一批并行调用**，墙钟约等于一批的耗时。

对比同一候选池上三种排序：
- bge（现状，单次调用）
- Qwen3-8B（并行分批）
- 融合：先 bge 粗排取前 20，再 Qwen3-8B 精排这 20（并行两批）

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/rerank_model_scale_ab.py --queries 40 --pool 100
"""

from __future__ import annotations

import argparse
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
EMAIL = "synth_scale@synth.local"
STRONG_MODEL = "Qwen/Qwen3-Reranker-8B"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", type=int, default=40)
    ap.add_argument("--pool", type=int, default=100)
    ap.add_argument("--batch", type=int, default=10)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=str(OUT_DIR / "rerank_model_scale_ab.json"))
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
        bge = MemoryReranker(timeout_seconds=20)
        creds = bge._load_credentials()
        endpoint = bge._endpoint(creds.get("base_url", ""))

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
        by_id = {x[0]: str(x[1]) for x in rows}
        ids = list(by_id)
        print("corpus=%d" % len(ids), flush=True)

        rng = random.Random(20261108)
        sample = rng.sample(range(len(ids)), min(args.queries, len(ids)))
        q_prompt = "为这条记忆生成 1 个用户可能问的问题（15 字内、口语化、不复述原词），只输出问题本身："

        def gen(idx):
            try:
                q = str(llm.invoke(q_prompt + by_id[ids[idx]]).content).strip()[:40]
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

        def score_batch(q, docs, model):
            try:
                with httpx.Client(timeout=120) as cl:
                    resp = cl.post(
                        endpoint,
                        headers={"Authorization": "Bearer " + creds["api_key"]},
                        json={
                            "model": model,
                            "query": q,
                            "documents": docs,
                            "top_n": len(docs),
                            "return_documents": False,
                        },
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                out = [0.0] * len(docs)
                for it in payload.get("results") or []:
                    i = int(it.get("index", -1))
                    if 0 <= i < len(docs):
                        out[i] = float(it.get("relevance_score") or 0.0)
                return out
            except Exception:
                return [0.0] * len(docs)

        def rerank_parallel(q, cand_ids, model, batch):
            docs = [by_id[i][:1000] for i in cand_ids]
            chunks = [(s, min(s + batch, len(docs))) for s in range(0, len(docs), batch)]
            scores = [0.0] * len(docs)
            with ThreadPoolExecutor(max_workers=min(8, len(chunks) or 1)) as pool:
                futs = {
                    pool.submit(score_batch, q, docs[s:e], model): (s, e) for s, e in chunks
                }
                for fut in as_completed(futs):
                    s, e = futs[fut]
                    scores[s:e] = fut.result()
            order = sorted(range(len(docs)), key=lambda i: -scores[i])
            return [cand_ids[i] for i in order], scores

        def work(case):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                q = case["query"]
                target = ids[case["idx"]]
                plan = MemoryRecallPolicy.build(q, owner)
                res = r._system2_deep_search(
                    q,
                    owner,
                    RetrievalOptions(
                        top_k=args.pool, prefer_deep=True, view_names=list(plan.views)
                    ),
                )
                pool_ids = [str(x.memory_id) for x in res]
                row = {"query": q, "in_pool": target in pool_ids, "pool": len(pool_ids)}
                if target not in pool_ids:
                    row.update({"bge": False, "qwen": False, "two_stage": False})
                    return row

                # bge 单次
                t = time.perf_counter()
                bge_order, _ = rerank_parallel(q, pool_ids, creds["model"], batch=len(pool_ids))
                row["bge"] = target in bge_order[:5]
                row["bge_s"] = round(time.perf_counter() - t, 2)

                # Qwen3-8B 并行分批
                t = time.perf_counter()
                qwen_order, _ = rerank_parallel(q, pool_ids, STRONG_MODEL, args.batch)
                row["qwen"] = target in qwen_order[:5]
                row["qwen_s"] = round(time.perf_counter() - t, 2)

                # 两段式：bge 取前 20 → Qwen 精排
                t = time.perf_counter()
                top20 = bge_order[:20]
                qwen2, _ = rerank_parallel(q, top20, STRONG_MODEL, args.batch)
                row["two_stage"] = target in qwen2[:5]
                row["two_stage_s"] = round(time.perf_counter() - t, 2)
                return row

        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, c) for c in cases]):
                results.append(fut.result())
        wall = round(time.perf_counter() - t0, 1)

        n = max(len(results), 1)
        in_pool = [x for x in results if x["in_pool"]]
        m = max(len(in_pool), 1)

        def rate(key):
            return round(sum(1 for x in in_pool if x[key]) / m * 100, 1)

        def lat(key):
            vals = [x.get(key, 0) for x in in_pool if key in x]
            return round(sum(vals) / max(len(vals), 1), 2)

        summary = {
            "corpus": len(ids),
            "n": len(results),
            "in_pool": len(in_pool),
            "pool_recall": round(len(in_pool) / n * 100, 1),
            "top5_rate_given_in_pool": {
                "bge": rate("bge"),
                "qwen8b_parallel": rate("qwen"),
                "two_stage": rate("two_stage"),
            },
            "latency_s": {
                "bge": lat("bge_s"),
                "qwen8b_parallel": lat("qwen_s"),
                "two_stage": lat("two_stage_s"),
            },
            "wall_seconds": wall,
            "rows": results,
        }
        Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
