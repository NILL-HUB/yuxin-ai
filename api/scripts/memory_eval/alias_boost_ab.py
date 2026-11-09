"""检索别名（Lorebook 式触发词）实验：让人怎么问都能对上记忆。

背景（2026-11-09 真实写入链路语料）：direct 98.5% 但 **colloquial 只有 5.8%**。
根因不是「没存锚点」，而是**用户口语用的是上位词/别称**：
记忆写「用户习惯在盒马买一周的西兰花、胡萝卜和鸡胸肉」，用户问「这周菜还够吃吗」——
「菜」与「西兰花」零共享词，向量也拉不回来。

情感陪伴类产品的做法（SillyTavern 的 World Info / Lorebook）是给每条记忆挂一组
**触发词**，命中即注入。本实验验证：给每条记忆生成 2–3 个「用户可能用的说法」，
加进词面索引后，colloquial 类问法能否被救回。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/alias_boost_ab.py --workers 4
"""

from __future__ import annotations

import argparse
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
CORPUS = OUT_DIR / "realpath_corpus.json"
QUERIES = OUT_DIR / "realpath_queries.json"
OUT = OUT_DIR / "alias_boost_ab.json"

ALIAS_PROMPT = (
    "下面是用户的一条记忆：\n{content}\n\n"
    "请写出 3 个**用户以后闲聊时可能用来指代这件事的说法**（各 2–6 字的词或短语），"
    "要求是上位词、口语说法或同义说法，不要照抄原文名词。\n"
    "只输出 JSON 数组，如 [\"买菜\",\"食材\",\"冰箱存货\"]。"
)

_TOKEN_RE = re.compile(r"[0-9A-Za-z_]+|[\u4e00-\u9fff]{2,}")


def _text(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def _json_arr(raw: str):
    raw = str(raw or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if m:
        raw = m.group(1).strip()
    s, e = raw.find("["), raw.rfind("]")
    if s < 0 or e <= s:
        return []
    try:
        data = json.loads(raw[s : e + 1])
    except Exception:
        return []
    return [str(x).strip()[:12] for x in data if str(x).strip()][:3]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 条记忆（快速验证）")
    args = ap.parse_args()

    mems = json.loads(CORPUS.read_text(encoding="utf-8"))
    if args.limit:
        mems = mems[: args.limit]
    queries = [
        q
        for q in json.loads(QUERIES.read_text(encoding="utf-8"))
        if q["kind"] in ("colloquial", "direct")
    ]
    print("memories=%d queries=%d" % (len(mems), len(queries)), flush=True)

    with app.app_context():
        from internal.service.language_model_service import LanguageModelService

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

        def gen(m):
            try:
                aliases = _json_arr(_text(llm.invoke(ALIAS_PROMPT.format(content=m["content"][:140]))))
            except Exception:
                aliases = []
            return m["memory_id"], aliases

        cache = OUT_DIR / "alias_cache.json"
        alias_of: dict[str, list[str]] = {}
        if cache.exists():
            alias_of = json.loads(cache.read_text(encoding="utf-8"))
            print("aliases_cached=%d" % len(alias_of), flush=True)
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            for fut in as_completed([pool.submit(gen, m) for m in mems]):
                mid, aliases = fut.result()
                if mid not in alias_of:
                    alias_of[mid] = aliases
        cache.write_text(json.dumps(alias_of, ensure_ascii=False), encoding="utf-8")
        ok = sum(1 for v in alias_of.values() if v)
        print("aliases_ok=%d/%d" % (ok, len(mems)), flush=True)

    # 两套倒排：content-only vs content+aliases
    def build(with_alias: bool):
        inv: dict[str, set[str]] = {}
        for m in mems:
            text = m["content"]
            if with_alias:
                text = text + " " + " ".join(alias_of.get(m["memory_id"], []))
            for tok in _tokens(text):
                inv.setdefault(tok, set()).add(m["memory_id"])
        total = max(len(mems), 1)
        idf = {t: math.log(1 + total / len(s)) for t, s in inv.items()}
        return inv, idf

    idx_base, idf_base = build(False)
    idx_alias, idf_alias = build(True)

    def rank(q: str, inv, idf, owner: str, top: int = 20):
        score: dict[str, float] = {}
        for tok in _tokens(q):
            for mid in inv.get(tok, ()):
                score[mid] = score.get(mid, 0.0) + idf.get(tok, 1.0)
        owner_ids = {m["memory_id"] for m in mems if m["owner"] == owner}
        ranked = [mid for mid in sorted(score, key=lambda k: -score[k]) if mid in owner_ids]
        return ranked[:top]

    from collections import Counter

    stats: dict[str, Counter] = {"base": Counter(), "alias": Counter()}
    for q in queries:
        for tag, (inv, idf) in (("base", (idx_base, idf_base)), ("alias", (idx_alias, idf_alias))):
            hits = rank(q["query"], inv, idf, q["owner"])
            stats[tag][(q["kind"], q["memory_id"] in hits)] += 1

    def rate(tag, kind):
        c = stats[tag]
        total = sum(v for (k, _), v in c.items() if k == kind)
        hit = sum(v for (k, h), v in c.items() if k == kind and h)
        return round(hit / max(total, 1) * 100, 1)

    summary = {
        "memories": len(mems),
        "queries": len(queries),
        "lexical_recall_at20": {
            "content_only": {k: rate("base", k) for k in ("direct", "colloquial")},
            "content_plus_alias": {k: rate("alias", k) for k in ("direct", "colloquial")},
        },
        "alias_samples": [
            {"content": m["content"][:40], "aliases": alias_of.get(m["memory_id"], [])}
            for m in mems[:6]
        ],
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
