"""评估集跑分：分离「排序质量」与「生产注入」两个口径。

为什么要分开
------------
生产对话召回的真实参数是 ``gated_recall``：``top_k=5`` + ``max_chars=6000``
（``start_user_memory_recall(max_tokens=1500)`` → 1500×4 字符预算），并且
``_assemble_text`` 只组装前 5 条。历史评估脚本用的是 ``max_chars=600``，比生产
预算紧 10 倍——注入容量被人为压缩，测出来的「注入命中率」低于生产实际。

本脚本两个模式，各自只发一次检索请求（避免重复 rerank 导致跑分过慢）：

- ``--mode rank``：``retrieve(plan=plan)`` → 目标 memory_id 是否命中及其名次。
  回答「排序有没有把目标排进可注入区」，与文本预算无关。
- ``--mode inject``：``retrieve_for_chat``（默认生产参数 6000/5）→ 关键词是否
  出现在注入文本里。回答「模型最终看到没看到」。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/run_eval_split.py --mode rank
    PYTHONPATH=/app/api python scripts/memory_eval/run_eval_split.py --mode inject
    PYTHONPATH=/app/api python scripts/memory_eval/run_eval_split.py --mode inject \
        --max-chars 600 --top-k 12 --out .../eval_inject_tight.json
"""

from __future__ import annotations

import argparse
import json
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


def _summarize(rows: list[dict], metric: str) -> dict:
    n = max(len(rows), 1)
    by_type: dict[str, dict] = {}
    for r in rows:
        b = by_type.setdefault(r["type"], {"n": 0, "hit": 0})
        b["n"] += 1
        b["hit"] += int(bool(r[metric]))
    for b in by_type.values():
        b["rate"] = round(b["hit"] / max(b["n"], 1) * 100, 1)

    # 按目标记忆聚合：同一记忆的多个问法高度相关，记忆级更接近独立样本
    by_mem: dict[str, list[dict]] = {}
    for r in rows:
        by_mem.setdefault(str(r.get("memory_id")), []).append(r)
    mem_any = sum(1 for v in by_mem.values() if any(x[metric] for x in v))
    mem_all = sum(1 for v in by_mem.values() if all(x[metric] for x in v))

    ranks = [r["rank"] for r in rows if r.get("rank")]
    return {
        "n": len(rows),
        "rate": round(sum(1 for r in rows if r[metric]) / n * 100, 1),
        "by_type": by_type,
        "memory_level": {
            "n_memories": len(by_mem),
            "any_rate": round(mem_any / max(len(by_mem), 1) * 100, 1),
            "all_rate": round(mem_all / max(len(by_mem), 1) * 100, 1),
        },
        "rank_dist": {
            "top1": sum(1 for x in ranks if x == 1),
            "top3": sum(1 for x in ranks if x <= 3),
            "top5": sum(1 for x in ranks if x <= 5),
            "top12": sum(1 for x in ranks if x <= 12),
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default=str(OUT_DIR / "eval_set_1k.json"))
    ap.add_argument("--mode", choices=["rank", "inject"], default="rank")
    ap.add_argument("--max-chars", type=int, default=6000)
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    ap.add_argument(
        "--variants-per-memory",
        type=int,
        default=0,
        help="每个目标记忆最多取几个问法（0=全部）；判分跑分用 1 可把样本压到记忆数",
    )
    args = ap.parse_args()

    items = json.loads(Path(args.set).read_text(encoding="utf-8"))
    if args.variants_per_memory:
        kept: dict[str, int] = {}
        subset = []
        for it in items:
            k = str(it.get("memory_id"))
            if kept.get(k, 0) >= args.variants_per_memory:
                continue
            kept[k] = kept.get(k, 0) + 1
            subset.append(it)
        items = subset
    suffix = "" if args.max_chars == 6000 else f"_{args.max_chars}"
    out_path = Path(args.out or OUT_DIR / f"eval_{args.mode}{suffix}.json")
    print(f"mode={args.mode} items={len(items)} max_chars={args.max_chars} top_k={args.top_k}", flush=True)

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
            target = str(item.get("memory_id") or "")
            row = {**item}
            if args.mode == "rank":
                ids: list[str] = []
                try:
                    from internal.model.memory_models import RetrievalOptions

                    plan = MemoryRecallPolicy.build(item["query"], owner)
                    # prefer_deep=True：System 1 命中时 ``retrieve`` 只返回一条
                    # memory_id="digest" 的摘要结果，拿不到具体节点 id——本口径要测
                    # 的是**深检排序**，必须绕开摘要快路径。
                    options = RetrievalOptions(
                        top_k=args.top_k,
                        prefer_deep=True,
                        view_names=list(plan.views),
                    )
                    results = r.retrieve(item["query"], owner, options, plan=plan)
                    ids = [str(getattr(x, "memory_id", "")) for x in results]
                except Exception:
                    ids = []
                row["hit"] = bool(target) and target in ids
                row["rank"] = ids.index(target) + 1 if target in ids else None
                row["retrieved"] = ids[:12]
                row["digest_only"] = ids == ["digest"]
            else:
                try:
                    text_out = r.retrieve_for_chat(
                        item["query"], owner, top_k=args.top_k, max_chars=args.max_chars
                    )
                except Exception:
                    text_out = ""
                row["hit"] = _hit(text_out or "", item.get("keywords") or [])
                row["a_tokens"] = _tokens(text_out or "")
                row["a_empty"] = not (text_out or "").strip()
                # 保存注入原文：语义判定（LLM judge）必须看模型真正看到的文本，
                # 只靠关键词匹配会把「同义表达命中」误判为未命中。
                row["inject_text"] = (text_out or "")[:2000]
            return row

    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for idx, fut in enumerate(as_completed([pool.submit(work, it) for it in items]), 1):
            rows.append(fut.result())
            if idx % 50 == 0:
                print(f"done {idx}/{len(items)}", flush=True)

    summary = {**_summarize(rows, "hit"), "mode": args.mode, "max_chars": args.max_chars,
               "top_k": args.top_k, "rows": rows}
    if args.mode == "inject":
        n = max(len(rows), 1)
        summary["a_empty"] = sum(1 for r in rows if r["a_empty"])
        summary["a_tokens_avg"] = round(sum(r["a_tokens"] for r in rows) / n, 1)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== EVAL ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
