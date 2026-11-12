"""召回延迟诊断：单条查询的真实耗时与通道级分解（规模语料下）。

为什么需要（2026-11-12）：750 条抽样评测跑了 28 分钟仍未完成（单条约 20s），
且 `py-spy`/wchan 显示线程都在等锁。已知两个共享资源会随并发退化：
- `MemoryQueryRewriter._executor` 是**类级 4 线程池** + `_MAX_INFLIGHT=8` 背压，
  高并发评测会让追问的指代消解被整体跳过（测出来的不是真实精度）；
- rerank 在 8 并发下会撞 SiliconFlow 429 后 fail-open 静默退回原顺序。

本脚本**串行**跑少量查询，给出可信的单条延迟，用于决定评测该用多大并发/样本量。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/diag_recall_latency.py \
        --queries-in /app/api/tmp/memory_eval/scale.local_fast_queries.json --per-kind 3
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections import Counter
from pathlib import Path

from app.http.app import app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="scale.local")
    ap.add_argument(
        "--queries-in", default="/app/api/tmp/memory_eval/scale.local_fast_queries.json"
    )
    ap.add_argument("--per-kind", type=int, default=3)
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.model.memory_models import RetrievalOptions
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """SELECT um.id::text, um.owner_account_id::text, um.memory_type,
                          um.content, um.embedding_node_id::text
                   FROM user_memory um JOIN account a ON a.id = um.owner_account_id
                   WHERE a.email LIKE :p AND um.status='active'
                   ORDER BY um.created_at"""
            ),
            {"p": "%@" + args.domain},
        ).fetchall()
        by_id = {r[0]: r for r in rows}
        print("memories=%d" % len(by_id), flush=True)

        frozen = json.loads(Path(args.queries_in).read_text(encoding="utf-8"))
        buckets: dict[str, list] = {}
        for it in frozen:
            mem = by_id.get(it["memory_id"])
            if mem is None:
                continue
            buckets.setdefault(it["kind"], []).append(
                {
                    "owner": mem[1],
                    "memory_id": mem[0],
                    "node_id": mem[4],
                    "type": str(mem[2]),
                    "content": str(mem[3]),
                    "kind": it["kind"],
                    "query": it["query"],
                    "history": it.get("history") or [],
                }
            )
        items = [x for k in sorted(buckets) for x in buckets[k][: args.per_kind]]
        print(
            "diag_queries=%d %s" % (len(items), dict(Counter(x["kind"] for x in items))),
            flush=True,
        )

        dm = a._get_service(DigestManager)
        retriever = MemoryRetriever(digest_manager=dm)

        by_kind: dict[str, list[float]] = {}
        print("%-11s %-8s %-9s %-6s %s" % ("kind", "ms", "hit", "hits", "query"), flush=True)
        for it in items:
            p = MemoryRecallPolicy.build(it["query"], it["owner"])
            opts = RetrievalOptions(top_k=12, prefer_deep=True, view_names=list(p.views))
            t0 = time.perf_counter()
            res = retriever.retrieve(
                it["query"],
                it["owner"],
                opts,
                plan=p,
                extra_queries=retriever._coref_queries(it["query"], it["history"]),
            )
            ms = (time.perf_counter() - t0) * 1000
            ids = [str(x.memory_id) for x in res]
            hit = it["memory_id"] in ids or (it["node_id"] and it["node_id"] in ids)
            by_kind.setdefault(it["kind"], []).append(ms)
            print(
                "%-11s %-8.0f %-9s %-6d %s"
                % (it["kind"], ms, "Y" if hit else "N", len(res), it["query"][:26]),
                flush=True,
            )

        print("", flush=True)
        for k, vals in by_kind.items():
            print(
                "%-11s n=%d avg=%.0fms p50=%.0fms max=%.0fms"
                % (k, len(vals), statistics.mean(vals), statistics.median(vals), max(vals)),
                flush=True,
            )
        allv = [v for vals in by_kind.values() for v in vals]
        if allv:
            print(
                "ALL         n=%d avg=%.0fms p50=%.0fms max=%.0fms"
                % (len(allv), statistics.mean(allv), statistics.median(allv), max(allv)),
                flush=True,
            )
        print(
            "\n判读：单条 avg 是**串行真实延迟**。评测并发 N 时若改写池(4 线程)/rerank(429) "
            "成为瓶颈，测出的精度会被压低下限——followup 尤其不能高并发测。",
            flush=True,
        )


if __name__ == "__main__":
    main()
