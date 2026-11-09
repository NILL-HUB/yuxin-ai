"""分层召回原型（并发版）：粗分片 → 片级汇总 → 选片 → 片内检索 → rerank。

并发说明（2026-11-08 用户指出）：上一版是**同步串行**跑的——40 条查询 × 2 次 LLM 调用
顺序排队，才拖到 25 分钟。LLM 调用是 I/O 等待，时间可以重叠、不该累加。本版把每条查询
的整体流程丢进线程池（默认 16 并发），并打印墙钟时间自证。

选片三种方式：
- cent：分片质心余弦（无 LLM）
- sum ：rerank(问题 × 分片汇总)
- llm ：LLM 直接读分片汇总选片

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/hierarchical_recall_ab.py \
        --queries 40 --ks 5 --top-shards 2 --tags cent,sum,llm --workers 16
"""

from __future__ import annotations

import argparse
import json
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
import numpy as np
from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
EMAIL = "synth_scale@synth.local"
NL = chr(10)


def _kmeans(x: np.ndarray, k: int, iters: int = 25, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    centers = x[rng.choice(len(x), size=k, replace=False)]
    labels = np.zeros(len(x), dtype=int)
    for _ in range(iters):
        labels = (x @ centers.T).argmax(axis=1)
        for i in range(k):
            mask = labels == i
            if mask.any():
                c = x[mask].mean(axis=0)
                centers[i] = c / (np.linalg.norm(c) + 1e-9)
    return labels


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", type=int, default=40)
    ap.add_argument("--ks", default="5")
    ap.add_argument("--top-shards", default="2")
    ap.add_argument("--per-shard", type=int, default=20)
    ap.add_argument("--tags", default="cent,sum,llm")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--out", default=str(OUT_DIR / "hierarchical_ab3.json"))
    args = ap.parse_args()
    t_start = time.perf_counter()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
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
                """SELECT um.id::text, um.content, e.embedding
                   FROM user_memory um
                   JOIN user_memory_embedding_1536 e ON e.memory_id = um.id
                   WHERE um.owner_account_id::text=:o AND um.status='active'"""
            ),
            {"o": owner},
        ).fetchall()
        ids = [x[0] for x in rows]
        contents = [str(x[1]) for x in rows]
        vecs = []
        for x in rows:
            vecs.append(
                np.array(
                    json.loads(x[2]) if isinstance(x[2], str) else x[2], dtype="float32"
                )
            )
        emb = np.array(vecs)
        emb = emb / (np.linalg.norm(emb, axis=1, keepdims=True) + 1e-9)
        print("corpus=%d" % len(ids), flush=True)

        rng = random.Random(20261108)
        sample = rng.sample(range(len(ids)), min(args.queries, len(ids)))
        q_prompt = "为这条记忆生成 1 个用户可能问的问题（15 字内、口语化、不复述原词），只输出问题本身："

        def gen_one(idx):
            try:
                q = str(llm.invoke(q_prompt + contents[idx]).content).strip()[:40]
            except Exception:
                return None
            return {"idx": idx, "query": q} if q else None

        cases = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(gen_one, i) for i in sample]):
                item = fut.result()
                if item:
                    cases.append(item)
        print(
            "queries=%d (%.1fs)" % (len(cases), time.perf_counter() - t_start), flush=True
        )

        shard_sets = {}
        for k in [int(x) for x in args.ks.split(",")]:
            labels = _kmeans(emb, k)
            parts = {}
            for c in range(k):
                members = np.where(labels == c)[0].tolist()
                if not members:
                    continue
                centroid = emb[members].mean(axis=0)
                centroid /= np.linalg.norm(centroid) + 1e-9
                parts[c] = {
                    "members": members,
                    "centroid": centroid,
                    "near": sorted(members, key=lambda i: -float(emb[i] @ centroid))[:4],
                    "summary": "",
                }

            def summarize(c):
                near = parts[c]["near"]
                try:
                    text = str(
                        llm.invoke(
                            "用不超过 15 字概括这组记忆的共同主题，只输出主题短语："
                            + NL
                            + NL.join(contents[i][:60] for i in near)
                        ).content
                    ).strip()[:40]
                except Exception:
                    text = ""
                return c, text

            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for fut in as_completed([pool.submit(summarize, c) for c in parts]):
                    c, text = fut.result()
                    parts[c]["summary"] = text
            shard_sets[k] = parts
            print(
                "k=%d shards=%d summaries=%d (%.1fs)"
                % (
                    k,
                    len(parts),
                    sum(1 for v in parts.values() if v["summary"]),
                    time.perf_counter() - t_start,
                ),
                flush=True,
            )

        enabled = {t.strip() for t in args.tags.split(",")}

        def embed_query(q):
            r = MemoryRetriever(digest_manager=dm)
            v = np.array(r._embed_query(q), dtype="float32")
            return v / (np.linalg.norm(v) + 1e-9)

        def rerank_top5(cand, q):
            items = []
            for i in cand:
                obj = type("X", (), {})()
                obj.content = contents[i][:1000]
                obj.score = 0.0
                obj.metadata = {}
                obj.memory_id = str(i)
                items.append(obj)
            return [int(x.memory_id) for x in reranker.rerank(q, items)[:5]]

        def pick_by_sum(q, parts, order_cent):
            docs = [parts[c]["summary"] for c in parts]
            try:
                creds = reranker._load_credentials()
                with httpx.Client(timeout=20) as cl:
                    resp = cl.post(
                        reranker._endpoint(creds.get("base_url", "")),
                        headers={"Authorization": "Bearer " + creds["api_key"]},
                        json={
                            "model": creds["model"],
                            "query": q,
                            "documents": docs,
                            "top_n": len(docs),
                            "return_documents": False,
                        },
                    )
                    payload = resp.json()
                sc = {
                    int(it["index"]): float(it.get("relevance_score") or 0)
                    for it in payload.get("results") or []
                }
                return sorted(range(len(docs)), key=lambda i: -sc.get(i, 0.0))
            except Exception:
                return order_cent

        def pick_by_llm(q, parts, order_cent):
            listing = NL.join(
                "%d. %s" % (i + 1, parts[c]["summary"])
                for i, c in enumerate(order_cent)
            )
            prompt = (
                "用户问题："
                + q
                + NL
                + "下面是一个用户的记忆分组主题："
                + NL
                + listing
                + NL
                + "请选出最可能包含答案的 2 组，只输出编号（如 1,3）："
            )
            try:
                raw = str(llm.invoke(prompt).content)
                picked = [int(x) - 1 for x in re.findall(r"\d+", raw)[:2]]
                picked = [i for i in picked if 0 <= i < len(order_cent)]
                if picked:
                    chosen = {order_cent[i] for i in picked}
                    return [order_cent[i] for i in picked] + [
                        c for c in order_cent if c not in chosen
                    ]
            except Exception:
                pass
            return order_cent

        def work(case):
            with app.app_context():
                q = case["query"]
                target = case["idx"]
                qv = embed_query(q)
                row = {"query": q}

                flat = np.argsort(-(emb @ qv))[:40].tolist()
                row["flat_cos40"] = target in rerank_top5(flat, q)

                for k, parts in shard_sets.items():
                    order_cent = sorted(
                        parts, key=lambda c: -float(parts[c]["centroid"] @ qv)
                    )
                    order_sum = (
                        pick_by_sum(q, parts, order_cent)
                        if "sum" in enabled and all(parts[c]["summary"] for c in parts)
                        else order_cent
                    )
                    order_llm = (
                        pick_by_llm(q, parts, order_cent)
                        if "llm" in enabled and all(parts[c]["summary"] for c in parts)
                        else order_cent
                    )
                    for s in [int(x) for x in args.top_shards.split(",")]:
                        for tag, order in (
                            ("cent", order_cent),
                            ("sum", order_sum),
                            ("llm", order_llm),
                        ):
                            if tag not in enabled or s > len(order):
                                continue
                            cand = []
                            for c in order[:s]:
                                members = parts[c]["members"]
                                top = np.argsort(-(emb[members] @ qv))[: args.per_shard]
                                cand.extend(members[i] for i in top)
                            row["k%d_s%d_%s" % (k, s, tag)] = target in rerank_top5(cand, q)
                return row

        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, c) for c in cases]):
                results.append(fut.result())
        wall = round(time.perf_counter() - t_start, 1)
        print("eval done in %.1fs wall (workers=%d)" % (wall, args.workers), flush=True)

        n = max(len(results), 1)
        keys = [k for k in results[0] if k != "query"]
        summary = {
            "corpus": len(ids),
            "n": len(results),
            "workers": args.workers,
            "wall_seconds": wall,
            "rates": {
                k: round(sum(1 for x in results if x[k]) / n * 100, 1) for k in keys
            },
            "rows": results,
        }
        Path(args.out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {k: v for k, v in summary.items() if k != "rows"},
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
