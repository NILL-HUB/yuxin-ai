"""分层并行召回原型：把「一次扁平 top-k」换成「按类型分片、每片独立配额、并行检索」。

要验证的两件事（2026-11-08）：
1. **精度**：不预先知道目标类型，只做「按类型分片 + 每片固定配额」，能否逼近
   「已知目标类型」的上限（实测 26.7% → 73.3%）？
2. **延迟**：分片并行后，总耗时是「最慢一片」而不是「所有片之和」？

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/sharded_recall_ab.py --queries 40 --per-shard 8
"""

from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
EMAIL = "synth_scale@synth.local"
TYPES = ("preference", "identity", "habit", "goal", "episode")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", type=int, default=40)
    ap.add_argument("--per-shard", type=int, default=8)
    ap.add_argument("--flat-k", type=int, default=40)
    ap.add_argument("--out", default=str(OUT_DIR / "sharded_ab.json"))
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever
        from internal.model.memory_models import RetrievalOptions
        from sqlalchemy import text

        dm = a._get_service(DigestManager)
        r = MemoryRetriever(digest_manager=dm)
        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

        owner = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": EMAIL}
        ).scalar()
        if not owner:
            print("scale owner missing")
            return
        rows = db.session.execute(
            text(
                """SELECT id::text, memory_type, content FROM user_memory
                   WHERE owner_account_id::text=:o AND status='active'
                   ORDER BY random() LIMIT :n"""
            ),
            {"o": owner, "n": args.queries},
        ).fetchall()
        total = db.session.execute(
            text(
                "SELECT count(*) FROM user_memory WHERE owner_account_id::text=:o AND status='active'"
            ),
            {"o": owner},
        ).scalar()
        print(f"corpus={total} sampled={len(rows)}", flush=True)

        prompt = "为这条记忆生成 1 个用户可能问的问题（15 字内、口语化、不复述原词），只输出问题本身："

        cases = []
        for mid, mtype, content in rows:
            try:
                q = str(llm.invoke(prompt + content).content).strip()[:40]
            except Exception:
                continue
            if q:
                cases.append({"memory_id": mid, "type": mtype, "query": q})

        def flat_hit(case) -> bool:
            plan = MemoryRecallPolicy.build(case["query"], owner)
            opt = RetrievalOptions(
                top_k=args.flat_k, prefer_deep=True, view_names=list(plan.views)
            )
            res = r._system2_deep_search(case["query"], owner, opt)
            return case["memory_id"] in {str(x.memory_id) for x in res}

        def shard(plan, case, mtype: str) -> set[str]:
            # view_filter 三元组：(允许标签, pg 类型, Episode 补充类型)
            vf = ({mtype}, {mtype}, {mtype})
            emb = r._embed_query(case["query"])
            out: set[str] = set()
            if emb:
                out |= {
                    str(x.memory_id)
                    for x in r._vector_recall(
                        emb, owner, args.per_shard, vf, None, "hot_warm"
                    )
                }
            out |= {
                str(x.memory_id)
                for x in r._tkg_recall(
                    case["query"], owner, args.per_shard, vf, None, "hot_warm"
                )
            }
            return out

        results = []
        for case in cases:
            plan = MemoryRecallPolicy.build(case["query"], owner)
            t0 = time.perf_counter()
            flat = flat_hit(case)
            flat_s = time.perf_counter() - t0

            t0 = time.perf_counter()
            union: set[str] = set()
            for mtype in TYPES:  # 串行分片（对照组）
                union |= shard(plan, case, mtype)
            serial_s = time.perf_counter() - t0
            sharded_serial = case["memory_id"] in union

            t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=len(TYPES)) as pool:
                parts = list(pool.map(lambda t: shard(plan, case, t), TYPES))
            parallel_s = time.perf_counter() - t0
            sharded_parallel = case["memory_id"] in set().union(*parts)

            results.append(
                {
                    "type": case["type"],
                    "flat": flat,
                    "sharded_serial": sharded_serial,
                    "sharded_parallel": sharded_parallel,
                    "flat_s": round(flat_s, 3),
                    "serial_s": round(serial_s, 3),
                    "parallel_s": round(parallel_s, 3),
                }
            )

        n = max(len(results), 1)

        def rate(key: str) -> float:
            return round(sum(1 for x in results if x[key]) / n * 100, 1)

        def avg(key: str) -> float:
            return round(sum(x[key] for x in results) / n, 3)

        summary = {
            "corpus": total,
            "n": len(results),
            "per_shard": args.per_shard,
            "flat_k": args.flat_k,
            "flat_rate": rate("flat"),
            "sharded_rate": rate("sharded_parallel"),
            "flat_latency": avg("flat_s"),
            "sharded_serial_latency": avg("serial_s"),
            "sharded_parallel_latency": avg("parallel_s"),
            "rows": results,
        }
        Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
