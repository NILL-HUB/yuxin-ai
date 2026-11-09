"""多查询召回 A/B：原查询 + 改写查询 **候选并集** → 统一 rerank → top-5。

为什么不是「用改写查询替换原查询」（2026-11-08 实测）：替换式在 125 条上救回
15/25 条未命中（60%），但同时打坏 8/100 条已命中（8%）——外推到 717 条净收益为负。
改写会丢掉原话里的时间/对象锚点，而 rerank 只认候选文本，丢了锚点就排不上来。

并集式（本脚本）只做加法：两个查询各自召回候选、按 memory_id 合并、用**原查询**统一
rerank。已命中的不会被踢掉，未命中的多一次机会。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/multi_query_ab.py \
        --result /app/api/tmp/memory_eval/synth_judge4.json --hit-sample 100
"""

from __future__ import annotations

import argparse
import json
import random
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
    ap.add_argument("--out", default=str(OUT_DIR / "multi_query_ab.json"))
    ap.add_argument(
        "--rewrite-model",
        default="",
        help="用指定 SiliconFlow 模型做改写（空=用记忆 feature 模型）；用于评估小模型是否够用",
    )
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
        sf = None
        if args.rewrite_model:
            creds = LanguageModelService.get_provider_credentials(model_type="rerank")
            sf = {"key": creds["api_key"], "base": "https://api.siliconflow.cn/v1"}

    def _rewrite(q: str) -> str:
        if sf is None:
            return _text_of(llm.invoke(REWRITE_PROMPT.format(query=q))).strip()
        import httpx

        with httpx.Client(timeout=20) as cl:
            resp = cl.post(
                sf["base"] + "/chat/completions",
                headers={"Authorization": f"Bearer {sf['key']}"},
                json={
                    "model": args.rewrite_model,
                    "messages": [
                        {"role": "user", "content": REWRITE_PROMPT.format(query=q)}
                    ],
                    "max_tokens": 80,
                    "temperature": 0,
                },
            )
            resp.raise_for_status()
            return str(resp.json()["choices"][0]["message"]["content"] or "").strip()

    def work(row: dict) -> dict:
        with app.app_context():
            from internal.model.memory_models import RetrievalOptions
            from internal.service.memory.recall_policy import MemoryRecallPolicy
            from internal.service.memory.retriever import MemoryRetriever

            q = row["query"]
            owner = row["owner"]
            try:
                rw = _text_of(llm.invoke(REWRITE_PROMPT.format(query=q))).strip()
                rw = rw.split("\n")[0].strip("「」\"'“”‘’？?。. ")[:60]
            except Exception:
                rw = ""
            r = MemoryRetriever(digest_manager=dm)
            # 召回计划用**原查询**（意图/视图来自用户真实意图）
            plan = MemoryRecallPolicy.build(q, owner)
            opt = RetrievalOptions(top_k=40, prefer_deep=True, view_names=list(plan.views))
            base = r._system2_deep_search(q, owner, opt)
            extra = r._system2_deep_search(rw, owner, opt) if rw else []
            seen = {str(x.memory_id) for x in base}
            merged = list(base) + [x for x in extra if str(x.memory_id) not in seen]
            merged = r._append_episode_recall(q, owner, opt, plan, merged)
            merged = r._maybe_rerank(q, merged)  # 统一用原查询判定相关性
            merged = r.apply_recall_plan(plan, merged)[:5]
            text = r._assemble_text(merged, 6000)
            # 精确口径：目标记忆 id 是否真的进了 top-5（关键词命中可能是同主题误判）
            target = str(row.get("memory_id") or "")
            hit_id = bool(target) and target in [str(x.memory_id) for x in merged]
            return {
                "type": row["type"],
                "was_hit": bool(row.get(key)),
                "query": q,
                "rewritten": rw,
                "hit_union": _hit(text, row.get("keywords") or []),
                "hit_union_id": hit_id,
                "pool_orig": len(base),
                "pool_union": len(merged),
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
        "miss_recovered": sum(1 for r in rec if r["hit_union"]),
        "miss_total": len(rec),
        "miss_recovery_rate": round(
            sum(1 for r in rec if r["hit_union"]) / max(len(rec), 1) * 100, 1
        ),
        "hit_broken": sum(1 for r in reg if not r["hit_union"]),
        "miss_recovered_id": sum(1 for r in rec if r["hit_union_id"]),
        "miss_recovery_id_rate": round(
            sum(1 for r in rec if r["hit_union_id"]) / max(len(rec), 1) * 100, 1
        ),
        "hit_broken_id": sum(1 for r in reg if not r["hit_union_id"]),
        "hit_total": len(reg),
        "hit_regression_rate": round(
            sum(1 for r in reg if not r["hit_union"]) / max(len(reg), 1) * 100, 1
        ),
        "rows": out,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== MULTI-QUERY AB ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
