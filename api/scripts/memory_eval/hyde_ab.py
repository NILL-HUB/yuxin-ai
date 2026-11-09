"""HyDE 对照：把「问题」改写成「记忆式陈述」再向量检索，能否救回口语改写类问法。

背景（2026-11-09 全量复测）：direct 99.0% / followup 82.2% / **colloquial 65.2%**。
口语改写类（「那玩意儿」代替「NESTA 折叠收纳箱」）与记忆原文没有共同词，词面通道帮不上，
只能靠向量语义——而同一用户的 200 条记忆语义高度同质，向量区分度有限。

HyDE 思路：让模型把问题写成一句**像记忆一样的陈述**（「我常喝的美式咖啡一杯 22 元」），
再用这句的向量去检索——陈述与记忆的表述分布更接近。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/hyde_ab.py --limit 200 --workers 10
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
NL = chr(10)

HYDE_PROMPT = """把下面这个问题改写成一句**像用户自述记忆一样的陈述句**（第一人称、15–30 字），
用于检索该用户的长期记忆。不要编造具体事实，不确定的地方保留泛指。只输出这句话。

问题：{q}"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--out", default=str(OUT_DIR / "hyde_ab.json"))
    args = ap.parse_args()

    corpus = json.loads((OUT_DIR / "scale_corpus_v2.json").read_text(encoding="utf-8"))
    content = {m["memory_id"]: m["content"] for p in corpus["personas"] for m in p["landed"]}
    queries = [
        q
        for q in json.loads((OUT_DIR / "scale_queries_v21.json").read_text(encoding="utf-8"))
        if q["kind"] == "colloquial"
    ][: args.limit]
    print("colloquial=%d" % len(queries), flush=True)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.model.memory_models import RetrievalOptions
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.reranker import MemoryReranker
        from internal.service.memory.retriever import MemoryRetriever

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        dm = a._get_service(DigestManager)
        reranker = MemoryReranker(timeout_seconds=20)

        def hyde(q):
            try:
                text = str(llm.invoke(HYDE_PROMPT.format(q=q)).content)
            except Exception:
                return ""
            return text.strip().split(NL)[0].strip("「」\"'“”‘’？?。. ")[:60]

        def work(it):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                q = it["query"]
                owner = it["owner"]
                target = it["memory_id"]
                plan = MemoryRecallPolicy.build(q, owner)
                vf = r._resolve_view_filter(list(plan.views))

                def top5_hit(embed_text: str) -> bool:
                    emb = r._embed_query(embed_text)
                    if not emb:
                        return False
                    cands = r._vector_recall(emb, owner, 40, vf, None, "hot_warm")
                    if not cands:
                        return False
                    objs = []
                    for c in cands:
                        o = type("X", (), {})()
                        o.content = str(getattr(c, "content", "") or "")[:1000]
                        o.score = float(getattr(c, "score", 0.0) or 0.0)
                        o.metadata = getattr(c, "metadata", {}) or {}
                        o.memory_id = str(c.memory_id)
                        objs.append(o)
                    ranked = reranker.rerank(q, objs)[:5]
                    return target in [x.memory_id for x in ranked]

                h = hyde(q)
                return {
                    "query": q,
                    "hyde": h,
                    "base": top5_hit(q),
                    "with_hyde": top5_hit(h) if h else False,
                    "both": top5_hit(q) or (top5_hit(h) if h else False),
                }

        rows = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, it) for it in queries]):
                rows.append(fut.result())

    n = max(len(rows), 1)
    summary = {
        "n": len(rows),
        "base": round(sum(1 for r in rows if r["base"]) / n * 100, 1),
        "with_hyde": round(sum(1 for r in rows if r["with_hyde"]) / n * 100, 1),
        "union": round(sum(1 for r in rows if r["both"]) / n * 100, 1),
        "samples": [
            {"q": r["query"], "hyde": r["hyde"], "base": r["base"], "hyde_hit": r["with_hyde"]}
            for r in rows[:8]
        ],
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("rows", "samples")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
