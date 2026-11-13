"""真实写入链路语料的端到端召回评估（生成问法 + 按类型统计 id 级命中）。

与 build_corpus_real_path 的分工：那边只管「用户说话 → 真实写入 → 落库」，
本脚本从**已落库**的记忆出发生成问法并评估，可反复重跑（语料不变时结果可比）。

三类问法（与真实用户分布对齐）：
- direct：带记忆里的实体词（真人最常这么问）
- colloquial：口语改写、不复述原文关键词（最难）
- followup：依赖上一轮的追问（需 history）

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/eval_realpath_v2.py --domain realpath2.local --workers 4
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
PROMPT = (
    "下面是一条用户记忆（系统从他自己的话里提炼的）：\n{content}\n\n"
    "请生成 3 个他以后可能问的问题，只输出 JSON：\n"
    '{{"direct":"...","colloquial":"...","followup":"...","prev":"..."}}\n'
    "- direct：像真人一样带上记忆里的实体词（≤15 字）\n"
    "- colloquial：口语化、不要复述原文关键词（≤15 字）\n"
    "- followup：依赖上一轮的追问（≤15 字），prev 是上一轮问题（≤12 字）"
)
TYPES = ("episode", "preference", "identity", "habit", "goal", "capability", "aversion")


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


def _latency(results: list) -> dict:
    """召回耗时（毫秒）均值与分位：规模压测要看延迟怎么随记忆量涨。"""
    import statistics

    ms = sorted(float(x.get("ms") or 0.0) for x in results)
    if not ms:
        return {}
    n = len(ms)

    def _pct(p):
        return round(ms[min(n - 1, int(n * p))], 1)

    return {
        "avg": round(statistics.mean(ms), 1),
        "p50": _pct(0.5),
        "p95": _pct(0.95),
        "max": round(ms[-1], 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="realpath2.local")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=str(OUT_DIR / "eval_realpath_v2.json"))
    # 查询集必须冻结：否则每跑一次 LLM 重新生成一批问法，两次分数不可比，
    # 无法判断某条通道是净收益还是净损失（2026-11-10 踩过）。
    ap.add_argument("--queries-in", default="", help="读入已冻结的查询集（跳过生成）")
    ap.add_argument("--queries-out", default="", help="把本次生成的查询集落盘用于后续对比")
    ap.add_argument("--equiv-threshold", default="0.88", help="同义记忆判定的余弦阈值")
    ap.add_argument("--details-out", default="", help="逐条明细（含注入内容）落盘路径")
    ap.add_argument(
        "--sample",
        type=int,
        default=0,
        help="每类抽样 N 条（0=全量）。高并发评测会让 rerank 撞 SiliconFlow 429 后 "
        "fail-open 静默退回原顺序（实测 8 并发 1500 条里 83 次），污染精度数字",
    )
    ap.add_argument(
        "--with-provider",
        action="store_true",
        help="与生产一致：传 extra_query_provider（级联改写/画像展开）",
    )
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

        rows = db.session.execute(
            text(
                """SELECT um.owner_account_id::text, um.id::text, um.memory_type, um.content,
                          coalesce(um.metadata->>'aliases','') AS aliases,
                          um.embedding_node_id::text AS node_id
                   FROM user_memory um JOIN account a ON a.id = um.owner_account_id
                   WHERE a.email LIKE :p AND um.status='active'
                     AND um.memory_type = ANY(:types)
                   ORDER BY um.created_at"""
            ),
            {"p": "%@" + args.domain, "types": list(TYPES)},
        ).fetchall()
        mems = [
            {
                "owner": r[0],
                "memory_id": r[1],
                "type": str(r[2]),
                "content": str(r[3]),
                "aliases": str(r[4] or ""),
                "node_id": str(r[5] or ""),
            }
            for r in rows
        ]
        print("memories=%d" % len(mems), flush=True)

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
        if args.queries_in:
            frozen = json.loads(Path(args.queries_in).read_text(encoding="utf-8"))
            by_id = {m["memory_id"]: m for m in mems}
            for it in frozen:
                mem = by_id.get(it["memory_id"])
                if mem is None:
                    continue  # 语料已变（记忆被删），跳过该问法
                items.append({**mem, "kind": it["kind"], "query": it["query"],
                              "history": it.get("history") or []})
            print("queries=%d (frozen) %s" % (len(items), dict(Counter(x["kind"] for x in items))), flush=True)
        else:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for fut in as_completed([pool.submit(gen, m) for m in mems]):
                    items.extend(fut.result())
            print("queries=%d %s" % (len(items), dict(Counter(x["kind"] for x in items))), flush=True)
            if args.queries_out:
                Path(args.queries_out).write_text(
                    json.dumps(
                        [{"memory_id": x["memory_id"], "owner": x["owner"],
                          "type": x["type"], "kind": x["kind"],
                          "query": x["query"], "history": x.get("history") or []} for x in items],
                        ensure_ascii=False, indent=2,
                    ),
                    encoding="utf-8",
                )

        def work(it):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                p = MemoryRecallPolicy.build(it["query"], it["owner"])
                opts = RetrievalOptions(
                    top_k=12, prefer_deep=True, view_names=list(p.views)
                )
                import time as _t

                _t0 = _t.perf_counter()
                res = r.retrieve(
                    it["query"],
                    it["owner"],
                    opts,
                    plan=p,
                    # 与生产一致：追问先做指代消解，消解结果作为无条件并集
                    extra_queries=r._coref_queries(it["query"], it.get("history")),
                    extra_query_provider=(
                        (lambda: r._rewrite_extra_queries(it["query"], it["owner"]))
                        if args.with_provider
                        else None
                    ),
                )
                elapsed_ms = (_t.perf_counter() - _t0) * 1000.0
                ids = [str(x.memory_id) for x in res]
                return {
                    "kind": it["kind"],
                    "type": it["type"],
                    "query": it["query"],
                    "memory_id": it["memory_id"],
                    "content": it["content"],
                    # 归一到 node_id 后，retrieve 返回 node_id；target 两种身份都认
                    "hit": it["memory_id"] in ids
                    or (bool(it.get("node_id")) and it["node_id"] in ids),
                    "ids": ids,
                    "ms": round(elapsed_ms, 1),
                    "injected": [
                        str(getattr(x, "content", "") or "")[:200] for x in res
                    ],
                }

        if args.sample and args.sample > 0 and len(items) > args.sample:
            buckets: dict[str, list] = {}
            for it in items:
                buckets.setdefault(it["kind"], []).append(it)
            items = [x for k in sorted(buckets) for x in buckets[k][: args.sample]]
            print(
                "sampled=%d %s" % (len(items), dict(Counter(x["kind"] for x in items))),
                flush=True,
            )

        results = []
        _done = 0
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            for fut in as_completed([pool.submit(work, it) for it in items]):
                results.append(fut.result())
                _done += 1
                if _done % 20 == 0 or _done == len(items):
                    print("  progress %d/%d" % (_done, len(items)), flush=True)

        # 内容级判定：id 级未命中时，注入集合里是否已有**同义记忆**（同一句话被
        # 写成两条、或两条记忆描述同一事实）。id 级口径会把这种情况算失败，但
        # 对用户而言信息已经注入——两种口径必须同时报告，不能用内容级替代 id 级。
        eq_threshold = float(args.equiv_threshold)
        misses = [x for x in results if not x["hit"] and x["injected"]]
        if misses:
            try:
                from internal.service.embeddings_service import EmbeddingsService

                emb = a._get_service(EmbeddingsService).embeddings
                for item in misses:
                    vecs = emb.embed_documents([item["content"]] + item["injected"])
                    tgt, cands = vecs[0], vecs[1:]
                    best_i, best_s = -1, 0.0
                    for i, v in enumerate(cands):
                        sim = sum(x * y for x, y in zip(tgt, v))
                        if sim > best_s:
                            best_i, best_s = i, sim
                    item["equiv_sim"] = round(best_s, 4)
                    item["equiv_hit"] = best_s >= eq_threshold
                    item["equiv_content"] = (
                        item["injected"][best_i] if best_i >= 0 else ""
                    )
            except Exception:
                print("内容级判定失败（忽略）", flush=True)

    def rate(sub):
        return round(sum(1 for x in sub if x["hit"]) / max(len(sub), 1) * 100, 1)

    summary = {
        "domain": args.domain,
        "memories": len(mems),
        "queries": len(results),
        "overall": rate(results),
        "overall_equivalent": round(
            sum(1 for x in results if x["hit"] or x.get("equiv_hit")) / max(len(results), 1) * 100,
            1,
        ),
        "latency_ms": _latency(results),
        "inject_avg": round(
            sum(len(x.get("ids") or []) for x in results) / max(len(results), 1), 1
        ),
        "by_kind": {
            k: {"n": len([x for x in results if x["kind"] == k]),
                "rate": rate([x for x in results if x["kind"] == k]),
                "equivalent": round(
                    sum(1 for x in results
                        if x["kind"] == k and (x["hit"] or x.get("equiv_hit")))
                    / max(len([x for x in results if x["kind"] == k]), 1) * 100, 1)}
            for k in sorted({x["kind"] for x in results})
        },
        "by_type": {
            t: {"n": len([x for x in results if x["type"] == t]),
                "rate": rate([x for x in results if x["type"] == t])}
            for t in sorted({x["type"] for x in results})
        },
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.details_out:
        Path(args.details_out).write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
