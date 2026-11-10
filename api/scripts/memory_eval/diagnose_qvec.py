"""定位「问法向量通道」在生产链路上丢在哪一步。

背景（2026-11-10）：离线原型里「base ∪ 问法通道 top-20」候选级并集把 overall
从 67.5% 拉到 95.6%，但接进生产 `retrieve()` 后实测只有 57%。必须查清损失点在
哪一环节，而不是靠猜：

  A 生产路径（现状，含问法通道）          -> 端到端命中
  B 生产路径但关掉问法通道                -> 对照基线
  C 问法通道 top-k 单独命中率             -> 通道本身有没有捞到目标
  D B∪C 并集（= 原型口径，候选级）        -> 复现原型的 95%
  E B∪C 并集再过 rerank 取 top_k          -> 验证「rerank 看不到问法」假设
  F 问法通道命中的目标，rerank 后排名      -> 精确指出被截断

用法（容器内，先冻结查询集）::

    PYTHONPATH=/app/api python scripts/memory_eval/diagnose_qvec.py \
        --domain realpath2.local --queries-in /app/api/tmp/memory_eval/queries_realpath2.json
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
    ap.add_argument("--domain", default="realpath2.local")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--top-k", type=int, default=12)
    ap.add_argument("--qchan-k", type=int, default=20)
    ap.add_argument("--queries-in", required=True)
    ap.add_argument("--out", default=str(OUT_DIR / "diagnose_qvec.json"))
    args = ap.parse_args()

    frozen = json.loads(Path(args.queries_in).read_text(encoding="utf-8"))
    # 冻结文件只存问法（memory_id/kind/query/history）；owner 从 DB 现查，
    # 避免语料重建后冻结文件里的 owner 失效。
    with app.app_context():
        from internal.extension.database_extension import db
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """SELECT um.id::text, um.owner_account_id::text
                   FROM user_memory um WHERE um.status='active'"""
            )
        ).fetchall()
        owner_by_mem = {r[0]: r[1] for r in rows}
    items = []
    for it in frozen:
        owner = it.get("owner") or owner_by_mem.get(it["memory_id"])
        if owner:
            items.append({**it, "owner": owner})
    frozen = items
    print("queries=%d" % len(frozen), flush=True)

    def work(it):
        with app.app_context():
            from internal.model.memory_models import RetrievalOptions
            from internal.service.memory.digest_manager import DigestManager
            from internal.service.memory.recall_policy import MemoryRecallPolicy
            from internal.service.memory.retriever import MemoryRetriever
            from app.http import asgi_app as a

            dm = a._get_service(DigestManager)
            r = MemoryRetriever(digest_manager=dm)
            q, owner, target = it["query"], it["owner"], it["memory_id"]
            p = MemoryRecallPolicy.build(q, owner)
            opts = RetrievalOptions(top_k=args.top_k, prefer_deep=True, view_names=list(p.views))
            coref = r._coref_queries(q, it.get("history"))

            # A 现状（含问法通道）
            prod = r.retrieve(q, owner, opts, plan=p, extra_queries=coref)
            ids_prod = [str(x.memory_id) for x in prod]

            # B 关掉问法通道
            orig_qv = r._question_vector_recall
            r._question_vector_recall = lambda *a, **k: []  # type: ignore[assignment]
            try:
                base = r.retrieve(q, owner, opts, plan=p, extra_queries=coref)
            finally:
                r._question_vector_recall = orig_qv  # type: ignore[assignment]
            ids_base = [str(x.memory_id) for x in base]

            # C 问法通道单独
            from internal.service.embeddings_service import EmbeddingsService

            qvec = a._get_service(EmbeddingsService).embeddings.embed_query(q)
            qv = orig_qv(qvec, owner, args.qchan_k, None, "hot_warm")
            ids_q = [str(x.memory_id) for x in qv]

            # D 并集（原型口径）
            union_map = {str(x.memory_id): x for x in base}
            for x in qv:
                union_map.setdefault(str(x.memory_id), x)
            union = list(union_map.values())
            ids_union = [str(x.memory_id) for x in union]

            # E 并集再 rerank，取 top-k（模拟「候选有、但重排后掉队」）
            # 追问场景必须用消解后的句子重排，与生产一致（原句没有内容词）
            rank_q = coref[0] if coref else q
            reranked = r._maybe_rerank(rank_q, union, owner)
            ids_rr = [str(x.memory_id) for x in reranked[: args.top_k]]

            # F 目标在 rerank 后的名次
            rank_rr = ids_rr.index(target) + 1 if target in ids_rr else -1
            rank_union = ids_union.index(target) + 1 if target in ids_union else -1
            return {
                "kind": it.get("kind", ""),
                "A_prod": target in ids_prod,
                "B_base": target in ids_base,
                "C_chan": target in ids_q,
                "D_union": target in ids_union,
                "E_rerank": target in ids_rr,
                "rank_union": rank_union,
                "rank_rr": rank_rr,
            }

    results = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for fut in as_completed([pool.submit(work, it) for it in frozen]):
            results.append(fut.result())

    def rate(key):
        return round(sum(1 for x in results if x[key]) / max(len(results), 1) * 100, 1)

    summary = {
        "n": len(results),
        "A_prod": rate("A_prod"),
        "B_base_no_qvec": rate("B_base"),
        "C_qvec_channel_only": rate("C_chan"),
        "D_union_candidate": rate("D_union"),
        "E_union_after_rerank": rate("E_rerank"),
        "by_kind": {
            k: {
                "n": len([x for x in results if x["kind"] == k]),
                "A": round(sum(1 for x in results if x["kind"] == k and x["A_prod"])
                           / max(len([x for x in results if x["kind"] == k]), 1) * 100, 1),
                "C": round(sum(1 for x in results if x["kind"] == k and x["C_chan"])
                           / max(len([x for x in results if x["kind"] == k]), 1) * 100, 1),
                "D": round(sum(1 for x in results if x["kind"] == k and x["D_union"])
                           / max(len([x for x in results if x["kind"] == k]), 1) * 100, 1),
            }
            for k in sorted({x["kind"] for x in results})
        },
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
