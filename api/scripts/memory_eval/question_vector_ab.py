"""问法多向量检索原型：把「用户可能怎么问」也向量化，用查询 ↔ 问法 的相似度召回。

背景（2026-11-10 实测）：写入侧对齐（别名 8 个 + 用户原话 + 问题锚点 6–8 条）把
真实链路语料的 colloquial 从 5.8% 提到 **47.4%** 后**彻底卡住**——加数量、加具象度
都不动。说明剩余失败是纯语义关系（「这周菜还够吃吗」↔「在盒马买西兰花…」），
字面匹配无解。

本原型验证：把每条记忆的「可能问法」分别做向量，查询直接与这些**问法向量**比相似度
（而不是与记忆摘要比）。问法的句式/意图与用户真实提问更接近，语义距离应显著更小。

不建表、不改生产：离线算完对比「只用现有通道」vs「并入问法通道」的 id 级命中。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/question_vector_ab.py --workers 3
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
import numpy as np
from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
BASE = "https://api.siliconflow.cn/v1"
NL = chr(10)
PROMPT = (
    "下面是一条用户记忆（系统从他自己的话里提炼的）：\n{content}\n\n"
    "请生成 3 个他以后可能问的问题，只输出 JSON：\n"
    '{{"direct":"...","colloquial":"...","followup":"...","prev":"..."}}\n'
    "- direct：带记忆里的实体词（≤15 字）\n"
    "- colloquial：口语化、不要复述原文关键词（≤15 字）\n"
    "- followup：依赖上一轮的追问（≤15 字），prev 上一轮问题（≤12 字）"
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
        return json.loads(raw[s:e + 1])
    except Exception:
        return {}


def _embed(key: str, model: str, texts: list[str], batch: int = 16) -> np.ndarray:
    out: list[list[float]] = []
    with httpx.Client(timeout=120) as cl:
        for i in range(0, len(texts), batch):
            chunk = texts[i : i + batch]
            vecs = None
            for attempt in range(4):
                try:
                    resp = cl.post(
                        BASE + "/embeddings",
                        headers={"Authorization": "Bearer " + key},
                        json={"model": model, "input": chunk},
                    )
                    if resp.status_code in (429, 500, 502, 503, 504):
                        import time

                        time.sleep(0.8 * (attempt + 1))
                        continue
                    resp.raise_for_status()
                    data = sorted(
                        resp.json()["data"], key=lambda d: int(d.get("index", 0))
                    )
                    vecs = [d["embedding"] for d in data]
                    break
                except Exception:
                    if attempt >= 3:
                        raise
                    import time

                    time.sleep(0.8 * (attempt + 1))
            if vecs is None or len(vecs) != len(chunk):
                raise RuntimeError("embedding 批次失败")
            out.extend(vecs)
    arr = np.array(out, dtype="float32")
    return arr / (np.linalg.norm(arr, axis=1, keepdims=True) + 1e-9)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="realpath2.local")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--topq", type=int, default=20, help="问法通道取多少条记忆")
    ap.add_argument("--out", default=str(OUT_DIR / "question_vector_ab.json"))
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.model.memory_models import RetrievalOptions
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever
        from sqlalchemy import text

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        dm = a._get_service(DigestManager)
        # 注意：必须取 embedding 模型的凭证，rerank 模型的 model 名不能用于 /embeddings（400）
        creds = LanguageModelService.get_provider_credentials(model_type="embedding")
        key, model = creds["api_key"], creds["model"]

        rows = db.session.execute(
            text(
                """SELECT um.owner_account_id::text, um.id::text, um.memory_type, um.content,
                          coalesce(um.metadata->>'questions','[]') AS qs
                   FROM user_memory um JOIN account a ON a.id=um.owner_account_id
                   WHERE a.email LIKE :p AND um.status='active' AND um.memory_type<>'diary'"""
            ),
            {"p": "%@" + args.domain},
        ).fetchall()
        mems = []
        for r in rows:
            raw_qs = r[4]
            if isinstance(raw_qs, list):
                qs = raw_qs
            else:
                try:
                    qs = json.loads(raw_qs) if raw_qs else []
                except Exception:
                    qs = []
            mems.append(
                {"owner": r[0], "memory_id": r[1], "type": str(r[2]),
                 "content": str(r[3]), "questions": [str(x) for x in qs]}
            )
        print("memories=%d" % len(mems), flush=True)

        # 1) 问法向量（每条记忆取问法的最大相似度）
        flat, owner_idx = [], []
        for i, m in enumerate(mems):
            for q in m["questions"]:
                flat.append(q)
                owner_idx.append(i)
        qvecs = _embed(key, model, flat) if flat else np.zeros((0, 1536), dtype="float32")
        print("question_vectors=%d" % len(flat), flush=True)

        def gen(m):
            try:
                data = _json(_text(llm.invoke(PROMPT.format(content=m["content"][:140]))))
            except Exception:
                data = {}
            out = []
            for kind in ("direct", "colloquial"):
                q = str(data.get(kind) or "").strip()[:40]
                if q:
                    out.append({**m, "kind": kind, "query": q, "history": []})
            q = str(data.get("followup") or "").strip()[:40]
            prev = str(data.get("prev") or "").strip()[:30]
            if q and prev:
                out.append({**m, "kind": "followup", "query": q, "history": [prev]})
            return out

        items = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(gen, m) for m in mems]):
                items.extend(fut.result())
        print("queries=%d %s" % (len(items), dict(Counter(x["kind"] for x in items))), flush=True)

        def qchannel(query: str) -> list[str]:
            if not len(flat):
                return []
            qv = _embed(key, model, [query])[0]
            sims = qvecs @ qv
            best: dict[int, float] = {}
            for j, s in enumerate(sims):
                i = owner_idx[j]
                if s > best.get(i, -1):
                    best[i] = float(s)
            top = sorted(best, key=lambda i: -best[i])[: args.topq]
            return [mems[i]["memory_id"] for i in top]

        def work(it):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                p = MemoryRecallPolicy.build(it["query"], it["owner"])
                opts = RetrievalOptions(top_k=12, prefer_deep=True, view_names=list(p.views))
                base = r.retrieve(
                    it["query"], it["owner"], opts, plan=p,
                    extra_queries=r._coref_queries(it["query"], it.get("history")),
                )
                base_ids = [str(x.memory_id) for x in base]
                hit_base = it["memory_id"] in base_ids

                extra = qchannel(it["query"])
                union = list(dict.fromkeys(base_ids + extra))
                return {
                    "kind": it["kind"],
                    "hit_base": hit_base,
                    # 候选级并集（重排前）：衡量「问法通道能不能把目标捞回来」
                    "hit_union": it["memory_id"] in union,
                    "q_n": len(extra),
                }

        results = []
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            for fut in as_completed([pool.submit(work, it) for it in items]):
                results.append(fut.result())

    def rate(sub, k):
        return round(sum(1 for x in sub if x[k]) / max(len(sub), 1) * 100, 1)

    summary = {
        "memories": len(mems),
        "queries": len(results),
        "base": {k: rate([x for x in results if x["kind"] == k], "hit_base")
                 for k in sorted({x["kind"] for x in results})},
        "union": {k: rate([x for x in results if x["kind"] == k], "hit_union")
                  for k in sorted({x["kind"] for x in results})},
    }
    summary["base"]["overall"] = rate(results, "hit_base")
    summary["avg_q_channel"] = round(sum(x.get("q_n", 0) for x in results) / max(len(results), 1), 1)
    summary["union"]["overall"] = rate(results, "hit_union")
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
