"""在「真实感语料」上按问法类型评估三条通道。

问法三类（见 build_realistic_corpus.py）：
- direct：带实体词（像真人）→ 词面/实体通道应当占优
- colloquial：口语改写、不复述关键词 → 语义/向量通道应当占优
- followup：依赖上一轮的追问（本轮只用 query 本身，history 留待多轮改造）

通道：
- vec ：生产 `_system2_deep_search(top_k=40)` → rerank top-5
- lex ：jieba 分词 + IDF 加权的词面通道（模拟实体/词面信号，无需 LLM）
- union：lex top-20 + vec 40 → rerank top-5

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/eval_channels_v2.py --limit 300


口径说明（2026-11-28）：本脚本直连候选池函数 `_system2_deep_search`，
只衡量候选池召回，**不等于生产端到端**（生产还包含 episode/日记补召、
plan 过滤、rerank 门槛与机密闸门）。引用数字时请标注「候选池口径」。"""

from __future__ import annotations

import argparse
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
CORPUS = OUT_DIR / "scale_corpus_v2.json"
QUERIES = OUT_DIR / "scale_queries_v2.json"
TOKEN_RE = re.compile(r"[0-9A-Za-z_]+|[\u4e00-\u9fff]{2,}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=300)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=str(OUT_DIR / "eval_channels_v2.json"))
    args = ap.parse_args()

    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    queries = json.loads(QUERIES.read_text(encoding="utf-8"))
    by_owner: dict[str, dict[str, str]] = {}
    for p in corpus["personas"]:
        by_owner[p["account_id"]] = {m["memory_id"]: m["content"] for m in p["landed"]}

    # 词面索引（每 owner 一份）
    inv: dict[str, dict[str, set[str]]] = {}
    idf: dict[str, dict[str, float]] = {}
    for owner, mems in by_owner.items():
        idx: dict[str, set[str]] = {}
        for mid, text in mems.items():
            for tok in set(TOKEN_RE.findall(text)):
                idx.setdefault(tok, set()).add(mid)
        inv[owner] = idx
        total = max(len(mems), 1)
        idf[owner] = {t: math.log(1 + total / len(s)) for t, s in idx.items()}

    items = queries[: args.limit] if args.limit else queries
    print("queries=%d owners=%d" % (len(items), len(by_owner)), flush=True)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.model.memory_models import RetrievalOptions
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.reranker import MemoryReranker
        from internal.service.memory.retriever import MemoryRetriever

        dm = a._get_service(DigestManager)
        reranker = MemoryReranker(timeout_seconds=20)

        def rerank_top5(cand, q, owner):
            mems = by_owner[owner]
            objs = []
            for i in cand:
                o = type("X", (), {})()
                o.content = mems.get(i, "")[:1000]
                o.score = 0.0
                o.metadata = {}
                o.memory_id = i
                objs.append(o)
            return {x.memory_id for x in reranker.rerank(q, objs)[:5]}

        def work(it):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                q = it["query"]
                owner = it["owner"]
                target = it["memory_id"]
                plan = MemoryRecallPolicy.build(q, owner)
                row = {"kind": it["kind"], "query": q}

                vec = r._system2_deep_search(
                    q,
                    owner,
                    RetrievalOptions(top_k=40, prefer_deep=True, view_names=list(plan.views)),
                )
                vec_ids = [str(x.memory_id) for x in vec]
                row["vec"] = target in rerank_top5(vec_ids, q, owner)

                score: dict[str, float] = {}
                for tok in set(TOKEN_RE.findall(q)):
                    for mid in inv.get(owner, {}).get(tok, ()):
                        score[mid] = score.get(mid, 0.0) + idf[owner].get(tok, 1.0)
                lex_ids = sorted(score, key=lambda m: -score[m])[:20]
                row["lex@20"] = target in lex_ids
                row["lex"] = target in rerank_top5(lex_ids, q, owner)

                union = list(dict.fromkeys(lex_ids + vec_ids))
                row["union"] = target in rerank_top5(union, q, owner)
                return row

        rows = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, it) for it in items]):
                rows.append(fut.result())

    def rate(sub, key):
        return round(sum(1 for x in sub if x[key]) / max(len(sub), 1) * 100, 1)

    kinds = sorted({r["kind"] for r in rows})
    summary = {
        "n": len(rows),
        "overall": {k: rate(rows, k) for k in ("vec", "lex@20", "lex", "union")},
        "by_kind": {
            kind: {
                "n": len([r for r in rows if r["kind"] == kind]),
                **{
                    k: rate([r for r in rows if r["kind"] == kind], k)
                    for k in ("vec", "lex@20", "lex", "union")
                },
            }
            for kind in kinds
        },
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
