"""融合策略对比：rerank 分与原混合分怎么合，才真的提升 top-5 命中。

背景（2026-11-07 实测）
----------------------
`MemoryReranker` 原本用 ``max(rerank_score, pre_score * 0.8)`` 融合。实测该公式
**让 rerank 完全失效**：Qwen3-Reranker 给无关项的分是 1e-5 量级、给正确项 0.2 量级，
而原混合分全都在 0.36–0.43 的窄带里——``pre*0.8`` 恒大于 ``rerank``，排序等于没变。
反例：「你现在有伴儿没」→ 目标「我单身，和两个朋友合租」rerank 排第 1、原分排第 14。

本脚本在同一批查询上对比四种排序策略的 top-5 命中率，用数据决定融合方式：

- ``pre``：只用原混合分
- ``rerank``：只用交叉编码器分
- ``rrf``：倒数排名融合（RRF，k 可调），尺度无关，两种信号各占一票
- ``rrf_weighted``：RRF + rerank 权重 2 倍（交叉编码器是直接判定，给更高权重）

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/fusion_eval.py --limit 120
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")


def _rrf_rank(
    pre: list[float], rr: list[float], k: int, rr_weight: float
) -> list[int]:
    n = len(pre)
    pre_order = sorted(range(n), key=lambda i: -pre[i])
    rr_order = sorted(range(n), key=lambda i: -rr[i])
    pre_rank = {idx: r for r, idx in enumerate(pre_order)}
    rr_rank = {idx: r for r, idx in enumerate(rr_order)}
    fused = {
        i: 1.0 / (k + pre_rank[i]) + rr_weight * 1.0 / (k + rr_rank[i]) for i in range(n)
    }
    return sorted(range(n), key=lambda i: -fused[i])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default=str(OUT_DIR / "eval_set_synth.json"))
    ap.add_argument("--limit", type=int, default=120)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--out", default=str(OUT_DIR / "fusion_eval.json"))
    args = ap.parse_args()

    items = json.loads(Path(args.set).read_text(encoding="utf-8"))
    # 每个目标记忆只取一个问法，样本更接近独立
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
    print(f"queries={len(picked)}", flush=True)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager

        dm = a._get_service(DigestManager)

    def work(item: dict) -> dict | None:
        with app.app_context():
            from internal.model.memory_models import RetrievalOptions
            from internal.service.memory.recall_policy import MemoryRecallPolicy
            from internal.service.memory.reranker import MemoryReranker
            from internal.service.memory.retriever import MemoryRetriever

            r = MemoryRetriever(digest_manager=dm)
            owner = item["owner"]
            q = item["query"]
            tgt = str(item["memory_id"])
            plan = MemoryRecallPolicy.build(q, owner)
            opt = RetrievalOptions(
                top_k=40, prefer_deep=True, view_names=list(plan.views)
            )
            try:
                cands = r._system2_deep_search(q, owner, opt)
            except Exception:
                return None
            ids = [str(c.memory_id) for c in cands]
            if tgt not in ids or len(cands) < 2:
                return {"query": q, "type": item["type"], "found": False}
            pre = [float(c.score or 0.0) for c in cands]
            rr = MemoryReranker(timeout_seconds=30, max_candidates=len(cands))
            scored = rr.rerank(q, list(cands))
            rr_scores = {
                str(s.memory_id): float((s.metadata or {}).get("rerank_score", 0.0))
                for s in scored
            }
            rr = [rr_scores.get(i, 0.0) for i in ids]

            def _hit5(order: list[int]) -> bool:
                return tgt in [ids[i] for i in order[:5]]

            pre_order = sorted(range(len(ids)), key=lambda i: -pre[i])
            rr_order = sorted(range(len(ids)), key=lambda i: -rr[i])
            out = {
                "query": q,
                "type": item["type"],
                "found": True,
                "n": len(ids),
                "hit_pre": _hit5(pre_order),
                "hit_rerank": _hit5(rr_order),
                "rank_pre": pre_order.index(ids.index(tgt)) + 1,
                "rank_rerank": rr_order.index(ids.index(tgt)) + 1,
            }
            for k in (5, 10, 20, 60):
                order = _rrf_rank(pre, rr, k, 1.0)
                out[f"hit_rrf{k}"] = _hit5(order)
                order_w = _rrf_rank(pre, rr, k, 2.0)
                out[f"hit_rrf{k}_w2"] = _hit5(order_w)
            return out

    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for idx, fut in enumerate(as_completed([pool.submit(work, it) for it in picked]), 1):
            res = fut.result()
            if res:
                rows.append(res)
            if idx % 20 == 0:
                print(f"done {idx}/{len(picked)}", flush=True)

    found = [r for r in rows if r.get("found")]
    n = max(len(found), 1)
    keys = [k for k in found[0] if k.startswith("hit_")] if found else []
    summary = {
        "n_queries": len(rows),
        "n_target_in_candidates": len(found),
        "candidate_recall": round(len(found) / max(len(rows), 1) * 100, 1),
        "strategies": {
            k: round(sum(1 for r in found if r[k]) / n * 100, 1) for k in keys
        },
        "median_rank": {
            "pre": sorted(r["rank_pre"] for r in found)[len(found) // 2] if found else None,
            "rerank": sorted(r["rank_rerank"] for r in found)[len(found) // 2] if found else None,
        },
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== FUSION ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
