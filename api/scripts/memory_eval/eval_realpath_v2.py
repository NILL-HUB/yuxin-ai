"""真实写入链路语料的端到端召回评估（生成问法 + 按类型统计 id 级命中）。

与 build_corpus_real_path 的分工：那边只管「用户说话 → 真实写入 → 落库」，
本脚本从**已落库**的记忆出发生成问法并评估，可反复重跑（语料不变时结果可比）。

三类问法（与真实用户分布对齐）：
- direct：带记忆里的实体词（真人最常这么问）
- colloquial：口语改写、不复述原文关键词（最难）
- followup：依赖上一轮的追问（需 history）

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/eval_realpath_v2.py --domain realpath2.local --workers 4
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
PROMPT = (
    "下面是一条用户记忆（系统从他自己的话里提炼的）：\n{content}\n\n"
    "请生成 3 个他以后可能问的问题，只输出 JSON：\n"
    '{{"direct":"...","colloquial":"...","followup":"...","prev":"..."}}\n'
    "- direct：像真人一样带上记忆里的实体词（≤15 字）\n"
    "- colloquial：口语化、不要复述原文关键词（≤15 字）\n"
    "- followup：依赖上一轮的追问（≤15 字），prev 是上一轮问题（≤12 字）"
)
TYPES = ("episode", "preference", "identity", "habit", "goal", "capability", "aversion")


def _text(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def _json(raw: str):
    raw = str(raw or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if m:
        raw = m.group(1).strip()
    s, e = raw.find("{"), raw.rfind("}")
    if s < 0 or e <= s:
        return {}
    try:
        return json.loads(raw[s : e + 1])
    except Exception:
        return {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="realpath2.local")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=str(OUT_DIR / "eval_realpath_v2.json"))
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.model.memory_models import RetrievalOptions
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever
        from sqlalchemy import text

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        dm = a._get_service(DigestManager)

        rows = db.session.execute(
            text(
                """SELECT um.owner_account_id::text, um.id::text, um.memory_type, um.content,
                          coalesce(um.metadata->>'aliases','') AS aliases
                   FROM user_memory um JOIN account a ON a.id = um.owner_account_id
                   WHERE a.email LIKE :p AND um.status='active'
                     AND um.memory_type = ANY(:types)
                   ORDER BY um.created_at"""
            ),
            {"p": "%@" + args.domain, "types": list(TYPES)},
        ).fetchall()
        mems = [
            {
                "owner": r[0],
                "memory_id": r[1],
                "type": str(r[2]),
                "content": str(r[3]),
                "aliases": str(r[4] or ""),
            }
            for r in rows
        ]
        print("memories=%d" % len(mems), flush=True)

        def gen(m):
            try:
                data = _json(_text(llm.invoke(PROMPT.format(content=m["content"][:140]))))
            except Exception:
                data = {}
            out = []
            for kind in ("direct", "colloquial"):
                q = str(data.get(kind) or "").strip()[:40]
                if q:
                    out.append({**m, "kind": kind, "query": q, "history": []})
            q = str(data.get("followup") or "").strip()[:40]
            prev = str(data.get("prev") or "").strip()[:30]
            if q and prev:
                out.append({**m, "kind": "followup", "query": q, "history": [prev]})
            return out

        items = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(gen, m) for m in mems]):
                items.extend(fut.result())
        print("queries=%d %s" % (len(items), dict(Counter(x["kind"] for x in items))), flush=True)

        def work(it):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                p = MemoryRecallPolicy.build(it["query"], it["owner"])
                opts = RetrievalOptions(
                    top_k=12, prefer_deep=True, view_names=list(p.views)
                )
                res = r.retrieve(
                    it["query"],
                    it["owner"],
                    opts,
                    plan=p,
                    # 与生产一致：追问先做指代消解，消解结果作为无条件并集
                    extra_queries=r._coref_queries(it["query"], it.get("history")),
                )
                ids = [str(x.memory_id) for x in res]
                return {"kind": it["kind"], "type": it["type"], "hit": it["memory_id"] in ids}

        results = []
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            for fut in as_completed([pool.submit(work, it) for it in items]):
                results.append(fut.result())

    def rate(sub):
        return round(sum(1 for x in sub if x["hit"]) / max(len(sub), 1) * 100, 1)

    summary = {
        "domain": args.domain,
        "memories": len(mems),
        "queries": len(results),
        "overall": rate(results),
        "by_kind": {
            k: {"n": len([x for x in results if x["kind"] == k]),
                "rate": rate([x for x in results if x["kind"] == k])}
            for k in sorted({x["kind"] for x in results})
        },
        "by_type": {
            t: {"n": len([x for x in results if x["type"] == t]),
                "rate": rate([x for x in results if x["type"] == t])}
            for t in sorted({x["type"] for x in results})
        },
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
