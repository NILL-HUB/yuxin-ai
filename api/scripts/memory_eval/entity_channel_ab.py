"""实体通道原型：查询实体 → 记忆（独立通道，不依赖 top-5 种子）。

背景（2026-11-08）：269 条记忆时端到端只有 22–30%，瓶颈是候选池（@100=40%）。
现有 TKG 只做「从 top-5 种子图扩展」，等于把宝押在已经错了的排序上。本脚本验证
**独立实体通道**能否单独提供召回：

1. LLM 为每条记忆抽 2–6 个关键实体（人物/地点/组织/产品/活动/物品）；
2. 建倒排索引，按 IDF 加权；
3. 查询侧同样抽实体 → 命中记忆按 idf 求和排序 → top-K；
4. 测：实体通道单独 recall@5/20/40；与向量通道并集后 rerank 的 top-5。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/entity_channel_ab.py --queries 40 --workers 16
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
EMAIL = "synth_scale@synth.local"
EXTRACT_PROMPT = (
    "从下面这句话里抽取 2–6 个关键实体（人物/地点/组织/产品/活动/物品/技能），"
    "用顿号分隔，只输出实体本身，不要解释：\n"
)
SPLIT_RE = re.compile(r"[、,，;；/\s]+")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", type=int, default=40)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--out", default=str(OUT_DIR / "entity_channel_ab.json"))
    ap.add_argument(
        "--queries-file",
        default=str(OUT_DIR / "scale_queries_60.json"),
        help="冻结问法集：存在则复用，不存在则生成后保存（跨实验可比的前提）",
    )
    args = ap.parse_args()
    t0 = time.perf_counter()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.model.memory_models import RetrievalOptions
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.reranker import MemoryReranker
        from internal.service.memory.retriever import MemoryRetriever
        from sqlalchemy import text

        dm = a._get_service(DigestManager)
        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        reranker = MemoryReranker(timeout_seconds=20)

        owner = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": EMAIL}
        ).scalar()
        rows = db.session.execute(
            text(
                """SELECT id::text, content FROM user_memory
                   WHERE owner_account_id::text=:o AND status='active'"""
            ),
            {"o": owner},
        ).fetchall()
        by_id = {x[0]: str(x[1]) for x in rows}
        ids = list(by_id)
        print("corpus=%d" % len(ids), flush=True)

        def extract(text):
            try:
                raw = str(llm.invoke(EXTRACT_PROMPT + text[:200]).content)
            except Exception:
                return []
            parts = [p.strip() for p in SPLIT_RE.split(raw) if p.strip()]
            return [p[:12] for p in parts if 2 <= len(p) <= 12][:6]

        # 1) 记忆侧实体（并发）
        mem_entities: dict[str, list[str]] = {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(extract, by_id[i]): i for i in ids}
            for fut in as_completed(futs):
                mem_entities[futs[fut]] = fut.result()
        covered = sum(1 for v in mem_entities.values() if v)
        print(
            "entities done: covered=%d/%d (%.1fs)"
            % (covered, len(ids), time.perf_counter() - t0),
            flush=True,
        )

        # 2) 倒排索引 + IDF
        inv: dict[str, set[str]] = {}
        for mid, ents in mem_entities.items():
            for e in ents:
                inv.setdefault(e, set()).add(mid)
        total = max(len(ids), 1)
        idf = {e: math.log(1 + total / len(s)) for e, s in inv.items()}

        qpath = Path(args.queries_file)
        if qpath.exists():
            cases = json.loads(qpath.read_text(encoding="utf-8"))
            print("queries=%d (frozen %s)" % (len(cases), qpath.name), flush=True)
        else:
            rng = random.Random(20261108)
            sample = rng.sample(range(len(ids)), min(args.queries, len(ids)))
            q_prompt = "为这条记忆生成 1 个用户可能问的问题（15 字内、口语化、不复述原词），只输出问题本身："

            def gen(idx):
                try:
                    q = str(llm.invoke(q_prompt + by_id[ids[idx]]).content).strip()[:40]
                except Exception:
                    return None
                return {"idx": idx, "query": q, "memory_id": ids[idx]} if q else None

            cases = []
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for fut in as_completed([pool.submit(gen, i) for i in sample]):
                    item = fut.result()
                    if item:
                        cases.append(item)
            qpath.write_text(
                json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print("queries=%d (frozen -> %s)" % (len(cases), qpath.name), flush=True)

        def entity_rank(q):
            ents = extract(q)
            score: dict[str, float] = {}
            for e in ents:
                for mid in inv.get(e, ()):  # 精确实体命中
                    score[mid] = score.get(mid, 0.0) + idf.get(e, 1.0)
            # 子串兜底：查询实体是记忆实体的子串（「咖啡」vs「美式咖啡」）
            if not score:
                for e in ents:
                    for key, mids in inv.items():
                        if e in key or key in e:
                            for mid in mids:
                                score[mid] = score.get(mid, 0.0) + idf.get(key, 1.0) * 0.5
            return sorted(score, key=lambda m: -score[m]), ents

        def rerank_top5(cand, q):
            items = []
            for i in cand:
                obj = type("X", (), {})()
                obj.content = by_id[i][:1000]
                obj.score = 0.0
                obj.metadata = {}
                obj.memory_id = i
                items.append(obj)
            return {x.memory_id for x in reranker.rerank(q, items)[:5]}

        def work(case):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                q = case["query"]
                target = case.get("memory_id") or ids[case["idx"]]
                plan = MemoryRecallPolicy.build(q, owner)
                row = {"query": q}

                erank, qents = entity_rank(q)
                row["q_entities"] = qents
                for k in (5, 20, 40):
                    row["ent@%d" % k] = target in erank[:k]

                vec = r._system2_deep_search(
                    q,
                    owner,
                    RetrievalOptions(top_k=40, prefer_deep=True, view_names=list(plan.views)),
                )
                vec_ids = [str(x.memory_id) for x in vec]
                row["vec@40"] = target in rerank_top5(vec_ids, q)

                union = list(dict.fromkeys(erank[:20] + vec_ids))
                row["union"] = target in rerank_top5(union, q)
                row["union_pool"] = len(union)
                return row

        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, c) for c in cases]):
                results.append(fut.result())
        wall = round(time.perf_counter() - t0, 1)

        n = max(len(results), 1)
        keys = [k for k in results[0] if k not in ("query", "q_entities", "union_pool")]
        summary = {
            "corpus": len(ids),
            "n": len(results),
            "entity_coverage": round(covered / max(len(ids), 1) * 100, 1),
            "rates": {k: round(sum(1 for x in results if x[k]) / n * 100, 1) for k in keys},
            "avg_union_pool": round(sum(x["union_pool"] for x in results) / n, 1),
            "wall_seconds": wall,
            "rows": results,
        }
        Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
