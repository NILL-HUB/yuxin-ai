"""语义判定（LLM judge）：注入文本里是否真的包含目标记忆。

为什么不能只看关键词
--------------------
关键词命中把「同义表达」判成未命中（实测：问「汇报时该长还是短」，目标记忆是
「用户喜欢简洁的回答风格」——语义完全命中，字面零重叠），会系统性低估准确率；
反过来「召回了同主题另一条记忆、恰好含关键词」又会被误判成命中。

本脚本让模型做一次严格判定：给定用户问题、目标记忆原文、实际注入给模型的记忆
片段，回答这段片段是否包含该记忆（或等价信息）。这是最终交付口径。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/judge_inject.py \
        --result /app/api/tmp/memory_eval/synth_inject1.json \
        --out /app/api/tmp/memory_eval/synth_judge.json
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

PROMPT = """你在评测一个助手的长期记忆召回效果。下面给出：
1. 用户问题
2. 一条「正确的记忆」（用户以前告诉过助手的信息）
3. 助手实际看到的记忆片段

请判断：**这段记忆片段里是否包含了这条正确记忆**（允许同义改写、缩写、要点式表述；
只要助手能据此回答用户问题就算包含；仅仅主题相同但信息不同算不包含）。

用户问题：{query}
正确记忆：{target}
记忆片段：
---
{inject}
---

只输出一个词：yes 或 no。"""


def _text_of(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    data = json.loads(Path(args.result).read_text(encoding="utf-8"))
    rows = data["rows"]
    print(f"rows={len(rows)}", flush=True)

    with app.app_context():
        from internal.service.language_model_service import LanguageModelService

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

    def judge(row: dict) -> dict:
        inject = row.get("inject_text") or ""
        target = row.get("content") or row.get("content_preview") or ""
        if not inject.strip():
            return {**row, "judged": False, "reason": "empty_inject"}
        prompt = PROMPT.format(
            query=row.get("query", ""), target=str(target)[:300], inject=inject[:2000]
        )
        try:
            ans = _text_of(llm.invoke(prompt)).strip().lower()
        except Exception:
            return {**row, "judged": False, "reason": "llm_error"}
        ok = bool(re.match(r"^[\s`*\"']*(yes|是|包含)", ans))
        return {**row, "judged": True, "hit_judge": ok}

    out = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for idx, fut in enumerate(as_completed([pool.submit(judge, r) for r in rows]), 1):
            out.append(fut.result())
            if idx % 100 == 0:
                print(f"done {idx}/{len(rows)}", flush=True)

    judged = [r for r in out if r.get("judged")]
    n = max(len(judged), 1)
    by_type: dict[str, dict] = {}
    for r in judged:
        b = by_type.setdefault(r["type"], {"n": 0, "hit": 0})
        b["n"] += 1
        b["hit"] += int(r["hit_judge"])
    for b in by_type.values():
        b["rate"] = round(b["hit"] / max(b["n"], 1) * 100, 1)

    by_mem: dict[str, list[dict]] = {}
    for r in judged:
        by_mem.setdefault(str(r.get("memory_id")), []).append(r)

    summary = {
        "n": len(judged),
        "unjudged": len(out) - len(judged),
        "judge_rate": round(sum(1 for r in judged if r["hit_judge"]) / n * 100, 1),
        "keyword_rate": round(
            sum(1 for r in judged if r.get("hit")) / n * 100, 1
        ),
        "by_type": by_type,
        "memory_level": {
            "n_memories": len(by_mem),
            "any_rate": round(
                sum(1 for v in by_mem.values() if any(x["hit_judge"] for x in v))
                / max(len(by_mem), 1)
                * 100,
                1,
            ),
            "all_rate": round(
                sum(1 for v in by_mem.values() if all(x["hit_judge"] for x in v))
                / max(len(by_mem), 1)
                * 100,
                1,
            ),
        },
        "rows": out,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== JUDGE ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
