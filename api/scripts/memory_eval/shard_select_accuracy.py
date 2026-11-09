"""分片选片准确率：目标记忆所在分片是否被选中（不接生产，只测选择能力）。

背景：前面的实验证明「无选片的分片是负优化」，而「已知目标类型时池内召回 73.3%」——
所以分片方案能否成立，取决于**选片准不准**。本脚本只测这一件事：

1. 每个 persona 的记忆按余弦 KMeans 聚成 K 个粗分片；
2. 每片用 LLM 写一句话主题汇总（离线产物，正式实现随巩固任务刷新）；
3. 对每条问法，用两种方式选片：
   - ``llm``：把 K 个汇总给 LLM，让它挑「最可能包含答案的 1–2 组」
   - ``rerank``：rerank(query, 汇总) 取 top1/top2
4. 指标：目标记忆所在分片是否被选中（hit@1 / hit@2），按问法类型分组。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/shard_select_accuracy.py \
        --sample 300 --ks 5,8 --workers 12
"""

from __future__ import annotations

import argparse
import json
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
import numpy as np
from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
CORPUS = OUT_DIR / "scale_corpus_v2.json"
QUERIES = OUT_DIR / "scale_queries_v2.json"
NL = chr(10)


def _kmeans(x: np.ndarray, k: int, iters: int = 25, seed: int = 11) -> np.ndarray:
    rng = np.random.default_rng(seed)
    centers = x[rng.choice(len(x), size=k, replace=False)]
    labels = np.zeros(len(x), dtype=int)
    for _ in range(iters):
        labels = (x @ centers.T).argmax(axis=1)
        for i in range(k):
            mask = labels == i
            if mask.any():
                c = x[mask].mean(axis=0)
                centers[i] = c / (np.linalg.norm(c) + 1e-9)
    return labels


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=300)
    ap.add_argument("--ks", default="5,8")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--out", default=str(OUT_DIR / "shard_select_accuracy.json"))
    args = ap.parse_args()

    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    queries = json.loads(QUERIES.read_text(encoding="utf-8"))

    rng = random.Random(20261109)
    by_kind: dict[str, list[dict]] = {}
    for q in queries:
        by_kind.setdefault(q["kind"], []).append(q)
    sample = []
    per_kind = max(args.sample // max(len(by_kind), 1), 1)
    for kind, items in by_kind.items():
        sample.extend(rng.sample(items, min(per_kind, len(items))))
    print("sample=%d %s" % (len(sample), Counter(x["kind"] for x in sample)), flush=True)

    with app.app_context():
        from internal.extension.database_extension import db
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.reranker import MemoryReranker
        from sqlalchemy import text

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        reranker = MemoryReranker(timeout_seconds=20)
        creds = reranker._load_credentials()
        endpoint = reranker._endpoint(creds.get("base_url", ""))

        shards: dict[tuple[str, int], dict] = {}
        for persona in corpus["personas"]:
            owner = persona["account_id"]
            ids = [m["memory_id"] for m in persona["landed"]]
            rows = db.session.execute(
                text(
                    """SELECT memory_id::text, embedding FROM user_memory_embedding_1536
                       WHERE memory_id::text = ANY(:ids)"""
                ),
                {"ids": ids},
            ).fetchall()
            emb_map = {}
            for mid, vec in rows:
                v = json.loads(vec) if isinstance(vec, str) else vec
                emb_map[mid] = np.array(v, dtype="float32")
            ids = [i for i in ids if i in emb_map]
            if len(ids) < 20:
                print("[%s] embeddings missing, skip" % persona["name"], flush=True)
                continue
            emb = np.array([emb_map[i] for i in ids])
            emb = emb / (np.linalg.norm(emb, axis=1, keepdims=True) + 1e-9)

            for k in [int(x) for x in args.ks.split(",")]:
                labels = _kmeans(emb, k)
                parts = {}
                for c in range(k):
                    members = np.where(labels == c)[0].tolist()
                    if not members:
                        continue
                    centroid = emb[members].mean(axis=0)
                    centroid /= np.linalg.norm(centroid) + 1e-9
                    near = sorted(members, key=lambda i: -float(emb[i] @ centroid))[:4]
                    summary = ""
                    try:
                        summary = str(
                            llm.invoke(
                                "用不超过 15 字概括这组记忆的共同主题，只输出主题短语："
                                + NL
                                + NL.join(persona["landed"][i]["content"][:60] for i in near)
                            ).content
                        ).strip()[:40]
                    except Exception:
                        pass
                    parts[c] = {
                        "members": [ids[i] for i in members],
                        "summary": summary,
                        "centroid": centroid,
                    }
                shards[(owner, k)] = parts
            print(
                "[%s] shards built for k=%s"
                % (persona["name"], args.ks),
                flush=True,
            )

        def select_llm(q, parts):
            listing = NL.join(
                "%d. %s" % (i + 1, parts[c]["summary"]) for i, c in enumerate(sorted(parts))
            )
            prompt = (
                "用户问题："
                + q
                + NL
                + "下面是一个用户的记忆分组主题："
                + NL
                + listing
                + NL
                + "请选出最可能包含答案的 2 组，只输出编号（如 1,3）："
            )
            try:
                raw = str(llm.invoke(prompt).content)
                picked = [int(x) - 1 for x in re.findall(r"\d+", raw)[:2]]
                return [i for i in picked if i in range(len(parts))]
            except Exception:
                return []

        def select_rerank(q, parts):
            keys = sorted(parts)
            docs = [parts[c]["summary"] or "（无主题）" for c in keys]
            try:
                with httpx.Client(timeout=20) as cl:
                    resp = cl.post(
                        endpoint,
                        headers={"Authorization": "Bearer " + creds["api_key"]},
                        json={
                            "model": creds["model"],
                            "query": q,
                            "documents": docs,
                            "top_n": len(docs),
                            "return_documents": False,
                        },
                    )
                    payload = resp.json()
                sc = {
                    int(it["index"]): float(it.get("relevance_score") or 0)
                    for it in payload.get("results") or []
                }
                return sorted(range(len(docs)), key=lambda i: -sc.get(i, 0.0))
            except Exception:
                return []

        def work(item):
            owner = item["owner"]
            k = int(args.ks.split(",")[0])
            parts = shards.get((owner, k))
            if not parts:
                return None
            target = item["memory_id"]
            tgt_shard = None
            for c, p in parts.items():
                if target in p["members"]:
                    tgt_shard = c
                    break
            if tgt_shard is None:
                return None
            order_keys = sorted(parts)
            tgt_pos = order_keys.index(tgt_shard)

            llm_pick = select_llm(item["query"], parts)
            rr_order = select_rerank(item["query"], parts)
            return {
                "kind": item["kind"],
                "k": k,
                "llm@1": tgt_pos in llm_pick[:1],
                "llm@2": tgt_pos in llm_pick[:2],
                "rerank@1": bool(rr_order) and rr_order[0] == tgt_pos,
                "rerank@2": tgt_pos in rr_order[:2],
                "n_shards": len(parts),
            }

        rows = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, it) for it in sample]):
                r = fut.result()
                if r:
                    rows.append(r)

    def rate(sub, key):
        return round(sum(1 for x in sub if x[key]) / max(len(sub), 1) * 100, 1)

    keys = ("llm@1", "llm@2", "rerank@1", "rerank@2")
    summary = {
        "n": len(rows),
        "overall": {k: rate(rows, k) for k in keys},
        "by_kind": {
            kind: {
                "n": len([r for r in rows if r["kind"] == kind]),
                **{k: rate([r for r in rows if r["kind"] == kind], k) for k in keys},
            }
            for kind in sorted({r["kind"] for r in rows})
        },
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
