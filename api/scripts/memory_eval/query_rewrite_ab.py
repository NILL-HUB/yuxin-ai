"""查询改写 A/B：口语问句 → 规范化检索查询，能否把未命中拉回来。

背景：2026-11-07 修复排序链路后，剩余失败几乎都是「目标已在候选池、rerank 也排进
前 5，但问法与记忆表述差得太远，需要推理才能判定同义」（例：问「我年底前要拿下啥」
→ 记忆「计划今年十一月前考下注册安全工程师」）。本脚本直接测**查询改写**这条杠杆：

- 只改**查询**，不改记忆、不改检索参数；改写时**不给模型看目标记忆**（否则等于泄题）；
- 同时测「未命中能否救回」与「已命中会不会被改写破坏」，给出净收益。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/query_rewrite_ab.py \
        --result /app/api/tmp/memory_eval/synth_judge4.json --hit-sample 100
"""

from __future__ import annotations

import argparse
import json
import random
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")

REWRITE_PROMPT = """把下面这句用户口语提问，改写成一句**更适合检索长期记忆**的完整查询：
- 补全省略的主语/对象/时间（用「我」作主语）；
- 用书面、完整的中文表达，保留原意；
- **不要编造任何具体事实**（不知道的品牌/数字/地点就保留泛指）；
- 只输出改写后的一句话，不要解释。

原问题：{query}"""


def _text_of(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def _hit(text: str, kws: list[str]) -> bool:
    return bool(text and kws and any(k in text for k in kws))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", required=True)
    ap.add_argument("--hit-sample", type=int, default=100)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=str(OUT_DIR / "rewrite_ab.json"))
    args = ap.parse_args()

    data = json.loads(Path(args.result).read_text(encoding="utf-8"))
    rows = [r for r in data["rows"] if r.get("judged", True)]
    key = "hit_judge" if "hit_judge" in (rows[0] if rows else {}) else "hit"
    misses = [r for r in rows if not r.get(key)]
    hits = [r for r in rows if r.get(key)]
    random.seed(20261108)
    sample_hits = random.sample(hits, min(args.hit_sample, len(hits)))
    picked = misses + sample_hits
    print(f"misses={len(misses)} hit_sample={len(sample_hits)} total={len(picked)}", flush=True)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        dm = a._get_service(DigestManager)

    def work(row: dict) -> dict:
        with app.app_context():
            from internal.service.memory.retriever import MemoryRetriever

            q = row["query"]
            try:
                rewritten = _text_of(llm.invoke(REWRITE_PROMPT.format(query=q))).strip()
                rewritten = rewritten.split("\n")[0].strip("「」\"'“”‘’？?。. ")[:60]
            except Exception:
                rewritten = ""
            r = MemoryRetriever(digest_manager=dm)
            try:
                text = r.retrieve_for_chat(
                    rewritten or q, row["owner"], top_k=5, max_chars=6000
                )
            except Exception:
                text = ""
            return {
                "type": row["type"],
                "was_hit": bool(row.get(key)),
                "query": q,
                "rewritten": rewritten,
                "hit_after": _hit(text or "", row.get("keywords") or []),
                "text_len": len(text or ""),
            }

    out = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for idx, fut in enumerate(as_completed([pool.submit(work, r) for r in picked]), 1):
            out.append(fut.result())
            if idx % 25 == 0:
                print(f"done {idx}/{len(picked)}", flush=True)

    rec = [r for r in out if not r["was_hit"]]
    reg = [r for r in out if r["was_hit"]]
    summary = {
        "n": len(out),
        "miss_recovered": sum(1 for r in rec if r["hit_after"]),
        "miss_total": len(rec),
        "miss_recovery_rate": round(
            sum(1 for r in rec if r["hit_after"]) / max(len(rec), 1) * 100, 1
        ),
        "hit_broken": sum(1 for r in reg if not r["hit_after"]),
        "hit_total": len(reg),
        "hit_regression_rate": round(
            sum(1 for r in reg if not r["hit_after"]) / max(len(reg), 1) * 100, 1
        ),
        "rows": out,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== REWRITE AB ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
