"""rerank 模型对比：同一个候选池，两个模型各排一次，看 top-5 命中与延迟。

背景（2026-11-07 实测）：Qwen3-Reranker-8B 在 SiliconFlow 上 20 条候选要
11–35s（远超 5s 召回预算），实际运行时几乎每次都被超时打断 → rerank 形同关闭；
bge-reranker-v2-m3 同样 20 条只要 0.4s。本脚本验证「换快模型会不会掉质量」。
"""

from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
MODELS = ("Qwen/Qwen3-Reranker-8B", "BAAI/bge-reranker-v2-m3")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default=str(OUT_DIR / "eval_set_synth.json"))
    ap.add_argument("--limit", type=int, default=60)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=str(OUT_DIR / "rerank_model_compare.json"))
    args = ap.parse_args()

    items = json.loads(Path(args.set).read_text(encoding="utf-8"))
    seen: set[str] = set()
    picked = []
    for it in items:
        mid = str(it.get("memory_id"))
        if mid in seen:
            continue
        seen.add(mid)
        picked.append(it)
        if len(picked) >= args.limit:
            break

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.reranker import MemoryReranker

        dm = a._get_service(DigestManager)
        creds = MemoryReranker(timeout_seconds=60)._load_credentials()

    def call(model: str, query: str, docs: list[str]) -> tuple[list[float], float]:
        t = time.time()
        with httpx.Client(timeout=120) as cl:
            resp = cl.post(
                f"{str(creds['base_url']).rstrip('/')}/rerank",
                headers={"Authorization": f"Bearer {creds['api_key']}"},
                json={
                    "model": model,
                    "query": query,
                    "documents": docs,
                    "top_n": len(docs),
                    "return_documents": False,
                },
            )
            resp.raise_for_status()
            payload = resp.json()
        scores = [0.0] * len(docs)
        for it in payload.get("results") or []:
            i = int(it.get("index", -1))
            if 0 <= i < len(docs):
                scores[i] = float(it.get("relevance_score") or 0.0)
        return scores, time.time() - t

    def work(item: dict) -> dict | None:
        with app.app_context():
            from internal.model.memory_models import RetrievalOptions
            from internal.service.memory.recall_policy import MemoryRecallPolicy
            from internal.service.memory.retriever import MemoryRetriever

            r = MemoryRetriever(digest_manager=dm)
            owner, q = item["owner"], item["query"]
            tgt = str(item["memory_id"])
            plan = MemoryRecallPolicy.build(q, owner)
            opt = RetrievalOptions(top_k=20, prefer_deep=True, view_names=list(plan.views))
            try:
                cands = r._system2_deep_search(q, owner, opt)
            except Exception:
                return None
            ids = [str(c.memory_id) for c in cands]
            if tgt not in ids:
                return {"found": False}
            docs = [str(c.content or "")[:1000] for c in cands]
            pos = ids.index(tgt)
            out = {"found": True, "n": len(ids)}
            for m in MODELS:
                try:
                    scores, elapsed = call(m, q, docs)
                except Exception as exc:
                    out[m] = {"error": str(exc)[:80]}
                    continue
                order = sorted(range(len(ids)), key=lambda i: -scores[i])
                out[m] = {
                    "top5": pos in order[:5],
                    "rank": order.index(pos) + 1,
                    "latency": round(elapsed, 2),
                }
            return out

    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for idx, fut in enumerate(as_completed([pool.submit(work, it) for it in picked]), 1):
            res = fut.result()
            if res:
                rows.append(res)
            if idx % 10 == 0:
                print(f"done {idx}/{len(picked)}", flush=True)

    found = [r for r in rows if r.get("found")]
    n = max(len(found), 1)
    summary = {"n_queries": len(rows), "n_found": len(found), "models": {}}
    for m in MODELS:
        ok = [r[m] for r in found if m in r and "error" not in r[m]]
        summary["models"][m] = {
            "n": len(ok),
            "top5_rate": round(sum(1 for x in ok if x["top5"]) / max(len(ok), 1) * 100, 1),
            "median_rank": sorted(x["rank"] for x in ok)[len(ok) // 2] if ok else None,
            "latency_avg": round(sum(x["latency"] for x in ok) / max(len(ok), 1), 2),
            "errors": sum(1 for r in found if m in r and "error" in r[m]),
        }
    Path(args.out).write_text(json.dumps({**summary, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
