"""为「真实写入链路」产出的语料生成三类问法（从**落库文本**出发）。

与 build_corpus_real_path 的分工：那边负责走真实写入并读回落库结果（可能因写入超时中断），
本脚本只做「已落库 → 问法」，可独立重跑。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/gen_queries_for_corpus.py \
        --corpus /app/api/tmp/memory_eval/realpath_corpus.json \
        --out /app/api/tmp/memory_eval/realpath_queries.json
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

PROMPT = (
    "下面是一条用户记忆（系统从他自己的话里提炼的）：\n{content}\n\n"
    "请生成 3 个他以后可能问的问题，只输出 JSON：\n"
    '{{"direct":"...","colloquial":"...","followup":"...","prev":"..."}}\n'
    "- direct：像真人一样带上记忆里的实体词（≤15 字）\n"
    "- colloquial：口语化、不要复述原文关键词（≤15 字）\n"
    "- followup：依赖上一轮的追问（≤15 字），prev 是上一轮问题（≤12 字）"
)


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
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=10)
    args = ap.parse_args()

    mems = json.loads(Path(args.corpus).read_text(encoding="utf-8"))
    print("memories=%d" % len(mems), flush=True)

    with app.app_context():
        from internal.service.language_model_service import LanguageModelService

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

        def one(m):
            try:
                data = _json(_text(llm.invoke(PROMPT.format(content=m["content"][:140]))))
            except Exception:
                data = {}
            base = {
                "owner": m["owner"],
                "memory_id": m["memory_id"],
                "type": m["type"],
                "content": m["content"],
            }
            out = []
            for kind in ("direct", "colloquial"):
                q = str(data.get(kind) or "").strip()[:40]
                if q:
                    out.append({**base, "kind": kind, "query": q, "history": []})
            q = str(data.get("followup") or "").strip()[:40]
            prev = str(data.get("prev") or "").strip()[:30]
            if q and prev:
                out.append({**base, "kind": "followup", "query": q, "history": [prev]})
            return out

        items = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(one, m) for m in mems]):
                items.extend(fut.result())

    Path(args.out).write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    from collections import Counter

    print("queries=%d %s" % (len(items), dict(Counter(x["kind"] for x in items))), flush=True)


if __name__ == "__main__":
    main()
