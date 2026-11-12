"""过滤「不可回答问法」：只保留记忆内容确实能回答的查询，再测召回精度。

为什么要这一步（2026-11-12 实测）：合成语料的问法由 LLM 基于记忆生成，但会产出
**问了记忆里没有的信息**的问题。实例：

    记忆: 用户早上靠小米手环的闹钟震动叫醒
    生成问法: 小米手环闹钟怎么关？      ← 记忆里没有任何「如何关闭」的信息

这类问法无论召回架构多好都不可能命中，会把精度系统性压低（实测 500 条同质
语料 26.4%，其中相当比例是这类噪声）。过滤后再测，才是架构的真实能力。

判定口径：给定「记忆内容（含锚点问法）」与「一个提问」，问模型：这条记忆能否
直接回答该问题（能 / 不能）。只按「能」保留。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/filter_answerable_queries.py \
        --domain scale.local \
        --queries-in /app/api/tmp/memory_eval/scale.local_fast_queries.json \
        --out /app/api/tmp/memory_eval/scale.local_answerable.json
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

PROMPT = """判断：下面这条记忆能否**直接回答**这个问题？

记忆：{content}
问题：{query}

规则：
- 「能」= 记忆里包含回答问题所需的事实（哪怕表述不同、需要一步推理）；
- 「不能」= 问题问的是记忆里**不存在**的信息（如记忆只提到设备名，却问「怎么设置」）。
只输出 JSON：{{"answerable": true 或 false, "reason": "不超过 12 字"}}
"""

_NL = chr(10)


def _json(raw: str):
    raw = str(raw or "").strip()
    s, e = raw.find("{"), raw.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        return json.loads(raw[s : e + 1])
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="scale.local")
    ap.add_argument(
        "--queries-in", default="/app/api/tmp/memory_eval/scale.local_fast_queries.json"
    )
    ap.add_argument("--out", default="")
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    with app.app_context():
        from internal.extension.database_extension import db
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.llm_activity_probe import LLMActivityProbe
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """SELECT um.id::text, um.content FROM user_memory um
                   JOIN account a ON a.id = um.owner_account_id
                   WHERE a.email LIKE :p AND um.status='active'"""
            ),
            {"p": "%@" + args.domain},
        ).fetchall()
        content_by_id = {r[0]: str(r[1] or "") for r in rows}

        items = json.loads(Path(args.queries_in).read_text(encoding="utf-8"))
        items = [x for x in items if x["memory_id"] in content_by_id]
        print("candidates=%d" % len(items), flush=True)

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

        def judge(it):
            prompt = PROMPT.format(
                content=content_by_id[it["memory_id"]][:260], query=it["query"]
            )
            try:
                msg = LLMActivityProbe.invoke_with_probe(
                    llm, prompt, feature_key="answerable_check", probe_interval=60
                )
                data = _json(getattr(msg, "content", msg)) or {}
                return it, bool(data.get("answerable")), str(data.get("reason") or "")
            except Exception as exc:
                # 判定失败按「可回答」处理（宁多保留，避免把真问题当噪声删掉）
                return it, True, "judge_err:%s" % str(exc)[:40]

        kept, dropped = [], []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(judge, it) for it in items]):
                it, ok, reason = fut.result()
                (kept if ok else dropped).append({**it, "_why": reason})

        print(
            "answerable=%d dropped=%d" % (len(kept), len(dropped)),
            flush=True,
        )
        from collections import Counter

        def dist(seq):
            return dict(Counter(x["kind"] for x in seq))

        print("kept_kinds=%s" % dist(kept), flush=True)
        print("dropped_kinds=%s" % dist(dropped), flush=True)
        for x in dropped[:5]:
            print("  DROP %s | %s | %s" % (x["kind"], x["query"][:26], x["_why"]), flush=True)

        out = args.out or str(
            Path(args.queries_in).with_name(Path(args.queries_in).stem + "_answerable.json")
        )
        Path(out).write_text(
            json.dumps(
                [
                    {
                        "owner": x["owner"],
                        "memory_id": x["memory_id"],
                        "type": x["type"],
                        "kind": x["kind"],
                        "query": x["query"],
                        "history": x.get("history") or [],
                    }
                    for x in kept
                ],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("out=%s" % out, flush=True)


if __name__ == "__main__":
    main()
