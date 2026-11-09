"""记忆质量评估集 v0：生成 + 跑分（真实库，固定 owner/查询缓存）。

用法（容器内）：
    PYTHONPATH=/app/api python scripts/memory_eval/run_eval.py [--rebuild]

评估集缓存：/app/api/tmp/memory_eval/eval_set.json（gitignored，不入库）
- 首次运行：从真实库取 30 条画像/情景记忆，用 LLM 生成「用户会怎么问」，
  写入缓存；后续复用同一批查询，保证可复现。
- --rebuild：强制重新生成（会换一批查询，基线不可比）。

指标：
- hit_rate：注入文本命中目标记忆关键词的比例（用户实际能看到）
- deep_hit_rate：深检召回命中比例（检索层上限）
- token_avg：平均注入 token（成本）
- by_type：按记忆类型拆分
"""

from __future__ import annotations

import argparse
import json
import random
import re
import time
from pathlib import Path

from app.http.app import app

OWNER = "ce9a8cd1-3481-42a0-b808-91cd7de3d474"  # 旧缓存兼容的默认 owner
SAMPLE_N = 100
MAX_PER_OWNER = 10  # 单用户最多 10 条，避免单用户偏置
CACHE = Path("/app/api/tmp/memory_eval/eval_set.json")
RESULT = Path("/app/api/tmp/memory_eval/eval_result.json")

QUERY_PROMPT = """根据下面这条用户记忆，生成一个用户可能会问的问题。
要求：
1. 口语化、自然，像用户真的会问的；
2. 15 字以内；
3. 不要直接复述记忆原文，要用同义表达；
4. 只输出问题本身，不要引号、不要解释。

记忆内容：
{content}"""


def _text_of(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def _clean_query(raw: str) -> str:
    q = raw.strip().splitlines()[0].strip()
    return q.strip("「」\"'“”‘’？?。. ")[:40]


def _keywords(content: str) -> list[str]:
    parts = re.split(r"[，。；、,.;:：！!？?\s（）()\[\]【】\"'“”‘’]+", content)
    return [p.strip()[:12] for p in parts if len(p.strip()) >= 4][:4]


def _tokens(text: str) -> int:
    try:
        from internal.core.context.budget import estimate_text_tokens

        return int(estimate_text_tokens(text or ""))
    except Exception:
        return max(1, len(text or "") // 2)


# 评估集排除规则（2026-11-05 误判审计）：直接采样会把「本就不该召回」的
# 记忆当成应命中，压低命中率并误导优化方向。
# - 机密：正确行为是「不注入、走确认」，不能算未命中；
# - 污染：把系统任务完成事件写成用户偏好（schedule_result），本就不该召回；
# - 操作记录：「用户要求删除/调用/搜索」是执行流水，不是用户画像。
_EXCLUDE_PATTERNS = (
    (re.compile(r"密码|口令|密钥|验证码"), "excluded_confidential"),
    (re.compile(r"schedule_result|定时任务.{0,12}(已完成|完成)"), "excluded_pollution"),
    (re.compile(r"用户要求(删除|调用|搜索|按)"), "excluded_operation"),
)


def classify_sample(content: str) -> str:
    text = str(content or "")
    for pattern, label in _EXCLUDE_PATTERNS:
        if pattern.search(text):
            return label
    return "should_hit"


def build_eval_set(llm) -> list[dict]:
    with app.app_context():
        from internal.extension.database_extension import db
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """
                SELECT owner_account_id::text, id::text, memory_type, content
                FROM user_memory
                WHERE owner_type='user'
                  AND owner_account_id IS NOT NULL
                  AND memory_type IN ('episode','preference','identity','habit','goal')
                  AND status = 'active'
                  AND content IS NOT NULL
                  AND char_length(content) BETWEEN 15 AND 200
                ORDER BY owner_account_id, id
                """
            )
        ).fetchall()

    # 跨用户采样：单用户最多 MAX_PER_OWNER 条，避免 16 条样本的统计噪声
    items: list[dict] = []
    per_owner: dict[str, int] = {}
    for owner, mem_id, mtype, content in rows:
        if len(items) >= SAMPLE_N:
            break
        owner = str(owner)
        if per_owner.get(owner, 0) >= MAX_PER_OWNER:
            continue
        if classify_sample(str(content)) != "should_hit":
            continue
        q = _clean_query(_text_of(llm.invoke(QUERY_PROMPT.format(content=content))))
        if not q:
            continue
        per_owner[owner] = per_owner.get(owner, 0) + 1
        items.append(
            {
                "owner": owner,
                "memory_id": str(mem_id),
                "type": str(mtype),
                "query": q,
                "keywords": _keywords(str(content)),
                # 只存前 60 字用于人工核对；不存完整内容，避免把隐私带进缓存/报告
                "content_preview": str(content)[:60],
            }
        )
    return items


def run_eval(items: list[dict]) -> dict:
    # 兼容旧缓存：评估集里可能残留机密/污染/操作记录样本，跑分前统一剔除，
    # 并单独统计被剔除数量（这些样本的「未命中」是正确行为，不是系统缺陷）。
    excluded: dict[str, int] = {}
    eligible: list[dict] = []
    for item in items:
        label = classify_sample(item.get("content_preview", ""))
        if label == "should_hit":
            eligible.append(item)
        else:
            excluded[label] = excluded.get(label, 0) + 1
    items = eligible

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.retriever import MemoryRetriever, RetrievalOptions

        dm = a._get_service(DigestManager)
        retriever = MemoryRetriever(digest_manager=dm)
        opts = RetrievalOptions(prefer_deep=True)

        rows = []
        for item in items:
            q = item["query"]
            kws = item["keywords"]
            owner = item.get("owner") or OWNER
            text_a = retriever.retrieve_for_chat(q, owner, max_chars=600)
            deep = retriever.retrieve(q, owner, options=opts)
            deep_text = "\n".join(str(getattr(x, "content", "")) for x in deep)
            rows.append(
                {
                    **item,
                    "a_tokens": _tokens(text_a),
                    "deep_n": len(deep),
                    "hit_a": any(k in (text_a or "") for k in kws),
                    "hit_deep": any(k in deep_text for k in kws),
                    "a_empty": not (text_a or "").strip(),
                }
            )
            print(
                f"[{len(rows)}/{len(items)}] {q!r} hitA={rows[-1]['hit_a']} "
                f"hitDeep={rows[-1]['hit_deep']} a_tok={rows[-1]['a_tokens']}",
                flush=True,
            )

    n = max(len(rows), 1)
    by_type: dict[str, dict] = {}
    for r in rows:
        bucket = by_type.setdefault(r["type"], {"n": 0, "hit_a": 0, "hit_deep": 0})
        bucket["n"] += 1
        bucket["hit_a"] += int(r["hit_a"])
        bucket["hit_deep"] += int(r["hit_deep"])
    for bucket in by_type.values():
        bucket["hit_a_rate"] = round(bucket["hit_a"] / max(bucket["n"], 1) * 100, 1)
        bucket["hit_deep_rate"] = round(bucket["hit_deep"] / max(bucket["n"], 1) * 100, 1)

    return {
        "n": len(rows),
        "hit_a": sum(1 for r in rows if r["hit_a"]),
        "hit_deep": sum(1 for r in rows if r["hit_deep"]),
        "hit_a_rate": round(sum(1 for r in rows if r["hit_a"]) / n * 100, 1),
        "hit_deep_rate": round(sum(1 for r in rows if r["hit_deep"]) / n * 100, 1),
        "a_empty": sum(1 for r in rows if r["a_empty"]),
        "a_tokens_avg": round(sum(r["a_tokens"] for r in rows) / n, 1),
        "excluded": excluded,
        "by_type": by_type,
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument(
        "--set",
        dest="set_path",
        default="",
        help="指定评估集 JSON（默认 api/tmp/memory_eval/eval_set.json）",
    )
    args = parser.parse_args()

    CACHE.parent.mkdir(parents=True, exist_ok=True)
    with app.app_context():
        from internal.service.language_model_service import LanguageModelService

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

    set_path = Path(args.set_path) if getattr(args, "set_path", "") else CACHE
    if set_path.exists() and not args.rebuild:
        items = json.loads(set_path.read_text(encoding="utf-8"))
        print(f"loaded eval set: {len(items)} items <- {set_path}", flush=True)
    else:
        print("building eval set...", flush=True)
        items = build_eval_set(llm)
        CACHE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"saved eval set: {len(items)} items -> {CACHE}", flush=True)

    summary = run_eval(items)
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== EVAL SUMMARY ===")
    print(
        json.dumps(
            {k: v for k, v in summary.items() if k != "rows"},
            ensure_ascii=False,
            indent=2,
        )
    )
    print(f"saved: {RESULT}")


if __name__ == "__main__":
    main()
