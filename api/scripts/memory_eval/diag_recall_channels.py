"""召回链路逐通道诊断：target 在哪个通道、哪个环节丢失。

背景（2026-11-12）：500 条规模语料评测只有 26.4%（73 条基线是 96.2%）。
已排除：向量缺失（500/500 完整）、跨账号污染（注入内容全属本账号）、
向量重复（distinct=500）。剩下要查的是「排序/候选池」：
- target 是否进了各召回通道的结果？
- 合并/截断时是否被挤掉？
- rerank 后排名多少？

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/diag_recall_channels.py \
        --queries-in /app/api/tmp/memory_eval/scale.local_fast_queries.json \
        --kind direct --limit 3
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from app.http.app import app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="scale.local")
    ap.add_argument(
        "--queries-in", default="/app/api/tmp/memory_eval/scale.local_fast_queries.json"
    )
    ap.add_argument("--kind", default="direct")
    ap.add_argument("--limit", type=int, default=3)
    ap.add_argument("--only-miss", action="store_true", default=True)
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.model.memory_models import RetrievalOptions
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """SELECT um.id::text, um.owner_account_id::text, um.content,
                          um.embedding_node_id::text
                   FROM user_memory um JOIN account a ON a.id = um.owner_account_id
                   WHERE a.email LIKE :p AND um.status='active'"""
            ),
            {"p": "%@" + args.domain},
        ).fetchall()
        by_id = {r[0]: r for r in rows}

        frozen = json.loads(Path(args.queries_in).read_text(encoding="utf-8"))
        picked = []
        for it in frozen:
            if it["kind"] != args.kind:
                continue
            mem = by_id.get(it["memory_id"])
            if mem is None:
                continue
            picked.append(
                {
                    "owner": mem[1],
                    "memory_id": mem[0],
                    "node_id": mem[3],
                    "content": str(mem[2]),
                    "query": it["query"],
                    "history": it.get("history") or [],
                }
            )
            if len(picked) >= args.limit:
                break

        dm = a._get_service(DigestManager)
        r = MemoryRetriever(digest_manager=dm)

        # ── 逐通道包装：记录每次通道返回里 target 的位置 ──
        hits: dict[str, list] = {}
        for name in (
            "_tkg_recall",
            "_vector_recall",
            "_question_vector_recall",
            "_community_recall",
            "_append_episode_recall",
            "_append_diary_recall",
        ):
            orig = getattr(r, name, None)
            if orig is None:
                continue

            def make(orig=orig, name=name):
                def inner(*args, **kwargs):
                    out = orig(*args, **kwargs)
                    try:
                        ids = [
                            str(getattr(x, "memory_id", x))
                            for x in (out or [])
                        ]
                        hits.setdefault(name, []).append(ids)
                    except Exception:
                        hits.setdefault(name, []).append([])
                    return out

                return inner

            setattr(r, name, make())

        from internal.service.memory import lexical_recall as lex_mod

        orig_lex = lex_mod.LexicalRecallService.search

        def lex_search(self, *args, **kwargs):
            out = orig_lex(self, *args, **kwargs)
            try:
                hits.setdefault("lexical", []).append(
                    [str(getattr(x, "memory_id", x)) for x in (out or [])]
                )
            except Exception:
                hits.setdefault("lexical", []).append([])
            return out

        lex_mod.LexicalRecallService.search = lex_search

        for it in picked:
            hits.clear()
            target_ids = {it["memory_id"], it["node_id"]}
            p = MemoryRecallPolicy.build(it["query"], it["owner"])
            opts = RetrievalOptions(top_k=12, prefer_deep=True, view_names=list(p.views))
            t0 = time.perf_counter()
            res = r.retrieve(
                it["query"],
                it["owner"],
                opts,
                plan=p,
                extra_queries=r._coref_queries(it["query"], it["history"]),
            )
            ms = (time.perf_counter() - t0) * 1000
            final = [str(x.memory_id) for x in res]
            print("=" * 78, flush=True)
            print("Q: %s" % it["query"], flush=True)
            print("TARGET: %s" % it["content"][:90], flush=True)
            print("views=%s  ms=%.0f  final_hit=%s" % (list(p.views), ms, bool(target_ids & set(final))), flush=True)
            for name, batches in hits.items():
                for idx, ids in enumerate(batches):
                    pos = [i for i, x in enumerate(ids) if x in target_ids]
                    print(
                        "  %-24s call%d n=%-3d target_rank=%s"
                        % (name, idx, len(ids), pos[:3] if pos else "-"),
                        flush=True,
                    )
            pos_final = [i for i, x in enumerate(final) if x in target_ids]
            print("  %-24s n=%-3d target_rank=%s" % ("FINAL(top12)", len(final), pos_final or "-"), flush=True)


if __name__ == "__main__":
    main()
