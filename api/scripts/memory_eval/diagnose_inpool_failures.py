"""诊断「目标在池内但没进 top-5」的失败类型——决定最后一段该投重排还是投写入。

对每条失败样本问两个 LLM 判断：
1. **目标记忆本身能不能回答这个问题？**（yes/no）
   - no → 说明这条问法是"生成的噪声"，或记忆本身写得太模糊（写入侧问题）
   - yes → 目标是对的，只是重排没把它排进前 5（重排问题）
2. **注入的 top-5 里有没有能回答的？**（yes/no）
   - yes → 用户其实拿到了答案（只是不是我们标注的那条，属于标注口径问题）

分类：
- ``rerank_miss``：目标可回答 + top5 里没有能回答的 → 重排漏了
- ``top5_ok``：目标可回答 + top5 里有能回答的 → 标注口径问题（非缺陷）
- ``memory_vague``：目标不可回答 → 记忆表述/问法生成问题

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/diagnose_inpool_failures.py --sample 120
"""

from __future__ import annotations

import argparse
import json
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
NL = chr(10)

ASK_TARGET = """问题：{q}
记忆：{m}
这条记忆能否直接回答该问题（或提供回答它所需的关键信息）？只回答 yes 或 no。"""

ASK_TOP5 = """问题：{q}
下面是助手实际看到的记忆片段：
{items}
这些片段里有没有能回答该问题的（任何一条即可）？只回答 yes 或 no。"""


def _yes(resp) -> bool:
    text = str(getattr(resp, "content", resp) or "").strip().lower()
    return bool(re.match(r"^[\s`*\"']*(yes|是)", text))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=120)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--out", default=str(OUT_DIR / "inpool_diagnosis.json"))
    args = ap.parse_args()

    corpus = json.loads((OUT_DIR / "scale_corpus_v2.json").read_text(encoding="utf-8"))
    content = {
        m["memory_id"]: m["content"] for p in corpus["personas"] for m in p["landed"]
    }
    queries = json.loads((OUT_DIR / "scale_queries_v2.json").read_text(encoding="utf-8"))
    rng = random.Random(20261109)
    sample = rng.sample(queries, min(args.sample, len(queries)))

    with app.app_context():
        from app.http import asgi_app as a
        from internal.model.memory_models import RetrievalOptions
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        dm = a._get_service(DigestManager)

        def work(it):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                q = it["query"]
                owner = it["owner"]
                target = it["memory_id"]
                plan = MemoryRecallPolicy.build(q, owner)
                opt = RetrievalOptions(top_k=200, prefer_deep=True, view_names=list(plan.views))
                pool = r._system2_deep_search(q, owner, opt)
                pool_ids = [str(x.memory_id) for x in pool]
                if target not in pool_ids:
                    return {"case": "not_in_pool", "kind": it["kind"], "query": q}

                reranked = r._maybe_rerank(q, pool)
                top5 = [str(x.memory_id) for x in reranked[:5]]
                if target in top5:
                    return {"case": "hit", "kind": it["kind"], "query": q}

                tgt_text = content.get(target, "")
                try:
                    tgt_ok = _yes(llm.invoke(ASK_TARGET.format(q=q, m=tgt_text[:200])))
                except Exception:
                    tgt_ok = None
                items = NL.join(
                    "- " + content.get(mid, "")[:80] for mid in top5 if content.get(mid)
                )
                try:
                    top5_ok = _yes(llm.invoke(ASK_TOP5.format(q=q, items=items)))
                except Exception:
                    top5_ok = None

                if tgt_ok and not top5_ok:
                    case = "rerank_miss"
                elif tgt_ok and top5_ok:
                    case = "top5_ok"
                elif tgt_ok is False:
                    case = "memory_vague"
                else:
                    case = "unknown"
                return {
                    "case": case,
                    "kind": it["kind"],
                    "query": q,
                    "target": tgt_text[:80],
                    "top5": [content.get(m, "")[:60] for m in top5],
                }

        rows = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, it) for it in sample]):
                rows.append(fut.result())

    counts = Counter(r["case"] for r in rows)
    by_kind = {
        kind: dict(Counter(r["case"] for r in rows if r["kind"] == kind))
        for kind in sorted({r["kind"] for r in rows})
    }
    summary = {
        "n": len(rows),
        "cases": dict(counts),
        "by_kind": by_kind,
        "samples": [r for r in rows if r["case"] == "rerank_miss"][:5]
        + [r for r in rows if r["case"] == "memory_vague"][:5],
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
