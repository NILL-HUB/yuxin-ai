"""1000+ 条评估集跑分（并发 6 线程，每任务独立 app context + retriever）。"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

SRC = Path("/app/api/tmp/memory_eval/eval_set_1k.json")
OUT = Path("/app/api/tmp/memory_eval/eval_result_1k.json")
WORKERS = 6


def _hit(text: str, kws: list[str]) -> bool:
    return bool(text and kws and any(k in text for k in kws))


def _tokens(text: str) -> int:
    try:
        from internal.core.context.budget import estimate_text_tokens

        return int(estimate_text_tokens(text or ""))
    except Exception:
        return max(1, len(text or "") // 2)


def main() -> None:
    items = json.loads(SRC.read_text(encoding="utf-8"))
    print(f"items: {len(items)}", flush=True)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager

        dm = a._get_service(DigestManager)

    def work(item: dict) -> dict:
        with app.app_context():
            from internal.service.memory.recall_policy import MemoryRecallPolicy
            from internal.service.memory.retriever import MemoryRetriever

            r = MemoryRetriever(digest_manager=dm)
            owner = item.get("owner") or ""
            retrieved_ids: list[str] = []
            try:
                plan = MemoryRecallPolicy.build(item["query"], owner)
                results = r.retrieve(item["query"], owner, plan=plan)
                retrieved_ids = [str(getattr(x, "memory_id", "")) for x in results]
            except Exception:
                retrieved_ids = []
            try:
                text_out = r.retrieve_for_chat(item["query"], owner, max_chars=600)
            except Exception:
                text_out = ""
            target = str(item.get("memory_id") or "")
            return {
                **item,
                "hit_a": _hit(text_out or "", item["keywords"]),
                # 检索命中：目标 memory_id 出现在结构化检索结果里（不依赖关键词匹配）
                "hit_retrieval": bool(target) and target in retrieved_ids,
                "rank": retrieved_ids.index(target) + 1 if target in retrieved_ids else None,
                "a_tokens": _tokens(text_out or ""),
                "a_empty": not (text_out or "").strip(),
            }

    rows = []
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = [pool.submit(work, it) for it in items]
        for idx, fut in enumerate(as_completed(futures), 1):
            rows.append(fut.result())
            if idx % 50 == 0:
                print(f"done {idx}/{len(items)}", flush=True)

    n = max(len(rows), 1)
    by_type: dict[str, dict] = {}
    for r in rows:
        b = by_type.setdefault(r["type"], {"n": 0, "hit": 0})
        b["n"] += 1
        b["hit"] += int(r["hit_a"])
    for b in by_type.values():
        b["rate"] = round(b["hit"] / max(b["n"], 1) * 100, 1)

    owners = sorted({r["owner"] for r in rows})
    group_a = set(owners[::2])
    group_b = set(owners[1::2])
    a_rows = [r for r in rows if r["owner"] in group_a]
    b_rows = [r for r in rows if r["owner"] in group_b]

    summary = {
        "n": len(rows),
        "hit": sum(1 for r in rows if r["hit_a"]),
        "rate": round(sum(1 for r in rows if r["hit_a"]) / n * 100, 1),
        "retrieval_rate": round(sum(1 for r in rows if r["hit_retrieval"]) / n * 100, 1),
        "a_empty": sum(1 for r in rows if r["a_empty"]),
        "a_tokens_avg": round(sum(r["a_tokens"] for r in rows) / n, 1),
        "group_a_rate": round(sum(1 for r in a_rows if r["hit_a"]) / max(len(a_rows), 1) * 100, 1),
        "group_b_rate": round(sum(1 for r in b_rows if r["hit_a"]) / max(len(b_rows), 1) * 100, 1),
        "by_type": by_type,
        "rows": rows,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== 1K EVAL ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
