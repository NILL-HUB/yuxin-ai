"""多轮指代消解 A/B：同一批追问，带 history 与不带 history 的召回对比。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/coref_ab.py --limit 200 --workers 8
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
QUERIES = OUT_DIR / "scale_queries_v2.json"


def _hit(text: str, kws: list[str]) -> bool:
    return bool(text and kws and any(k in text for k in kws))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=str(OUT_DIR / "coref_ab.json"))
    args = ap.parse_args()

    corpus = json.loads((OUT_DIR / "scale_corpus_v2.json").read_text(encoding="utf-8"))
    contents = {}
    for p in corpus["personas"]:
        for m in p["landed"]:
            contents[m["memory_id"]] = m["content"]

    items = [
        q
        for q in json.loads(QUERIES.read_text(encoding="utf-8"))
        if q["kind"] == "followup"
    ][: args.limit]
    print("followups=%d" % len(items), flush=True)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.retriever import MemoryRetriever

        dm = a._get_service(DigestManager)

        def work(it):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                kws = [
                    p.strip()[:12]
                    for p in contents.get(it["memory_id"], "").replace("，", " ").split()
                    if len(p.strip()) >= 2
                ][:4]
                try:
                    base = r.retrieve_for_chat(
                        it["query"], it["owner"], top_k=5, max_chars=6000
                    )
                except Exception:
                    base = ""
                try:
                    with_hist = r.retrieve_for_chat(
                        it["query"],
                        it["owner"],
                        top_k=5,
                        max_chars=6000,
                        history=it.get("history") or None,
                    )
                except Exception:
                    with_hist = ""
                return {
                    "query": it["query"],
                    "prev": (it.get("history") or [""])[-1],
                    "base": _hit(base, kws),
                    "with_history": _hit(with_hist, kws),
                }

        rows = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, it) for it in items]):
                rows.append(fut.result())

    n = max(len(rows), 1)
    summary = {
        "n": len(rows),
        "base": round(sum(1 for r in rows if r["base"]) / n * 100, 1),
        "with_history": round(sum(1 for r in rows if r["with_history"]) / n * 100, 1),
        "recovered": sum(1 for r in rows if r["with_history"] and not r["base"]),
        "broken": sum(1 for r in rows if r["base"] and not r["with_history"]),
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
