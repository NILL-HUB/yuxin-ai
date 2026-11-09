"""合成语料评估：同时测「检索命中」与「注入命中」。

两个指标口径不同，必须分开看：

- **检索命中（retrieval）**：``retrieve(plan=plan)`` 返回的结构化结果里是否包含
  **目标记忆的 memory_id**。这是最严格的口径——不依赖关键词匹配，不会因为
  「召回了同主题的另一条记忆、恰好也含关键词」而被误判为命中。
- **注入命中（injection）**：``retrieve_for_chat`` 组装出的注入文本里是否出现目标
  记忆的关键词。这是模型**实际看到**的内容，含 ``max_chars`` 截断与机密屏蔽。

真实对话里模型只看得到注入文本，所以最终交付指标看 injection；retrieval 用来区分
「没召回」与「召回了但被截断/排序挤出注入区」——两者修复方向完全不同。
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")


def _hit(text: str, kws: list[str]) -> bool:
    return bool(text and kws and any(k in text for k in kws))


def _tokens(text: str) -> int:
    try:
        from internal.core.context.budget import estimate_text_tokens

        return int(estimate_text_tokens(text or ""))
    except Exception:
        return max(1, len(text or "") // 2)


def _keywords(content: str) -> list[str]:
    parts = re.split(r"[，。；、,.;:：！!？?\s（）()\[\]【】\"'“”‘’]+", content)
    return [p.strip()[:12] for p in parts if len(p.strip()) >= 4][:4]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default=str(OUT_DIR / "eval_set_synth.json"))
    ap.add_argument("--out", default=str(OUT_DIR / "eval_result_synth.json"))
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--top-k", type=int, default=12)
    args = ap.parse_args()

    items = json.loads(Path(args.set).read_text(encoding="utf-8"))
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
            owner = item.get("owner") or item.get("account_id") or ""
            kws = item.get("keywords") or _keywords(item.get("content") or "")
            retrieved_ids: list[str] = []
            try:
                plan = MemoryRecallPolicy.build(item["query"], owner)
                results = r.retrieve(item["query"], owner, plan=plan)
                retrieved_ids = [str(getattr(x, "memory_id", "")) for x in results]
            except Exception:
                retrieved_ids = []
            try:
                text_out = r.retrieve_for_chat(
                    item["query"], owner, top_k=args.top_k, max_chars=600
                )
            except Exception:
                text_out = ""
            return {
                **item,
                "keywords": kws,
                "hit_retrieval": str(item.get("memory_id")) in retrieved_ids,
                "rank": (
                    retrieved_ids.index(str(item.get("memory_id"))) + 1
                    if str(item.get("memory_id")) in retrieved_ids
                    else None
                ),
                "hit_inject": _hit(text_out or "", kws),
                "a_tokens": _tokens(text_out or ""),
                "a_empty": not (text_out or "").strip(),
            }

    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(work, it) for it in items]
        for idx, fut in enumerate(as_completed(futures), 1):
            rows.append(fut.result())
            if idx % 50 == 0:
                print(f"done {idx}/{len(items)}", flush=True)

    n = max(len(rows), 1)

    def _rate(key: str, subset=None) -> float:
        sub = subset if subset is not None else rows
        return round(sum(1 for r in sub if r[key]) / max(len(sub), 1) * 100, 1)

    by_type: dict[str, dict] = {}
    for r in rows:
        b = by_type.setdefault(r["type"], {"n": 0, "ret": 0, "inj": 0, "empty": 0})
        b["n"] += 1
        b["ret"] += int(r["hit_retrieval"])
        b["inj"] += int(r["hit_inject"])
        b["empty"] += int(r["a_empty"])
    for b in by_type.values():
        b["retrieval_rate"] = round(b["ret"] / max(b["n"], 1) * 100, 1)
        b["inject_rate"] = round(b["inj"] / max(b["n"], 1) * 100, 1)

    # 按目标记忆聚合（同一记忆多个问法相关，按记忆平均更接近独立样本）
    by_mem: dict[str, list[dict]] = {}
    for r in rows:
        by_mem.setdefault(str(r.get("memory_id")), []).append(r)
    mem_level = {
        "n_memories": len(by_mem),
        "retrieval_rate": round(
            sum(1 for v in by_mem.values() if all(x["hit_retrieval"] for x in v))
            / max(len(by_mem), 1)
            * 100,
            1,
        ),
        "inject_any_rate": round(
            sum(1 for v in by_mem.values() if any(x["hit_inject"] for x in v))
            / max(len(by_mem), 1)
            * 100,
            1,
        ),
        "inject_all_rate": round(
            sum(1 for v in by_mem.values() if all(x["hit_inject"] for x in v))
            / max(len(by_mem), 1)
            * 100,
            1,
        ),
    }

    summary = {
        "n": len(rows),
        "n_memories": len(by_mem),
        "retrieval_rate": _rate("hit_retrieval"),
        "inject_rate": _rate("hit_inject"),
        "a_empty": sum(1 for r in rows if r["a_empty"]),
        "a_tokens_avg": round(sum(r["a_tokens"] for r in rows) / n, 1),
        "by_type": by_type,
        "memory_level": mem_level,
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== SYNTH EVAL ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
