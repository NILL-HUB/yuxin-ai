"""候选池规模诊断：目标记忆进候选池的概率随池大小怎么变。

rerank 只能重排「已经进池」的候选——池子没捞到的记忆，排序再好也召回不了。
本脚本对每个查询取 40 条候选，统计目标在 top-10/15/20/30/40 里的比例，用来定
「扩展倍数 × top_k」应该多大，同时给出 rerank 候选上限该设多少。
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default=str(OUT_DIR / "eval_set_synth.json"))
    ap.add_argument("--limit", type=int, default=120)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=str(OUT_DIR / "pool_recall.json"))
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

        dm = a._get_service(DigestManager)

    def work(item: dict) -> dict:
        with app.app_context():
            from internal.model.memory_models import RetrievalOptions
            from internal.service.memory.recall_policy import MemoryRecallPolicy
            from internal.service.memory.retriever import MemoryRetriever

            r = MemoryRetriever(digest_manager=dm)
            owner, q = item["owner"], item["query"]
            tgt = str(item["memory_id"])
            plan = MemoryRecallPolicy.build(q, owner)
            opt = RetrievalOptions(top_k=40, prefer_deep=True, view_names=list(plan.views))
            try:
                cands = r._system2_deep_search(q, owner, opt)
            except Exception:
                cands = []
            ids = [str(c.memory_id) for c in cands]
            pos = ids.index(tgt) + 1 if tgt in ids else None
            return {"type": item["type"], "pos": pos, "n": len(ids)}

    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for idx, fut in enumerate(as_completed([pool.submit(work, it) for it in picked]), 1):
            rows.append(fut.result())
            if idx % 30 == 0:
                print(f"done {idx}/{len(picked)}", flush=True)

    n = max(len(rows), 1)
    res = {
        "n": len(rows),
        "avg_pool": round(sum(r["n"] for r in rows) / n, 1),
        **{
            f"recall@{k}": round(
                sum(1 for r in rows if r["pos"] and r["pos"] <= k) / n * 100, 1
            )
            for k in (5, 10, 15, 20, 30, 40)
        },
        "by_type": {},
        "rows": rows,
    }
    for t in {r["type"] for r in rows}:
        sub = [r for r in rows if r["type"] == t]
        res["by_type"][t] = {
            "n": len(sub),
            **{
                f"recall@{k}": round(
                    sum(1 for r in sub if r["pos"] and r["pos"] <= k) / max(len(sub), 1) * 100, 1
                )
                for k in (5, 20)
            },
        }
    Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
