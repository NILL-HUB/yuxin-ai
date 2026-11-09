"""重生成 followup 问法：让追问**真的能由目标记忆回答**（修语料噪声）。

问题（2026-11-09 诊断）：旧 followup 生成时只要求「依赖上一轮的追问」，模型经常写出
目标记忆根本答不了的问题（9/21 memory_vague），把 retrieval 的分数拖低——这是测量噪声，
不是检索缺陷。

新口径：先让模型从记忆里挑一个**可被追问的点**，再围绕它构造「上一轮问题 + 本轮追问」，
并强制要求「追问的答案必须在该记忆里」。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/regen_followups.py --workers 12
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
CORPUS = OUT_DIR / "scale_corpus_v2.json"
QUERIES_V2 = OUT_DIR / "scale_queries_v2.json"
OUT = OUT_DIR / "scale_queries_v21.json"

PROMPT = """下面是一条用户记忆：
{content}

请生成一组两轮对话的问法，JSON：{{"prev":"...","followup":"..."}}
要求：
1. prev：一句**引出这条记忆里某个对象**的问题（≤12 字）；
2. followup：一句**围绕该对象追问**的问题（≤12 字），**答案必须能在这条记忆里找到**；
3. 两句都不复述记忆原文的完整句子，口语化；
4. 只输出 JSON，不要解释。"""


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
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    mems = [m for p in corpus["personas"] for m in p["landed"]]
    owner_of = {m["memory_id"]: p["account_id"] for p in corpus["personas"] for m in p["landed"]}
    old = json.loads(QUERIES_V2.read_text(encoding="utf-8"))
    others = [q for q in old if q["kind"] != "followup"]
    print("memories=%d old_followups=%d" % (len(mems), len(old) - len(others)), flush=True)

    with app.app_context():
        from internal.service.language_model_service import LanguageModelService

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

        def one(m):
            try:
                data = _json(_text(llm.invoke(PROMPT.format(content=m["content"][:150]))))
            except Exception:
                return None
            prev = str(data.get("prev") or "").strip()[:30]
            follow = str(data.get("followup") or "").strip()[:30]
            if not prev or not follow:
                return None
            return {
                "owner": owner_of[m["memory_id"]],
                "memory_id": m["memory_id"],
                "type": m["type"],
                "kind": "followup",
                "query": follow,
                "history": [prev],
            }

        rows = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(one, m) for m in mems]):
                r = fut.result()
                if r:
                    rows.append(r)
    merged = others + rows
    OUT.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    print("new_followups=%d total=%d -> %s" % (len(rows), len(merged), OUT.name), flush=True)


if __name__ == "__main__":
    main()
