"""记忆召回缓存真实复测（2026-12-19）：同一批 24 题在关缓存/开缓存冷/开缓存热三态对比。

验证目标（真实 1000 条落库语料 + 真实 DeepSeek/embedding/rerank/Neo4j/PG/Redis）：
- cache_off：关闭召回缓存，测基线；
- cache_on_cold：清空评测专用前缀后首轮，测缓存写入开销与冷路径精度不退化；
- cache_on_warm：同一批任务第二轮，统计三缓存命中与延迟下降、retrieval_full 仍 100%；
- hot_concurrency：同一条已预热查询 20 并发 32 次，验证热点重复请求不再触发 LLM/远程
  embedding/rerank，共享线程池压力显著下降（以及记录实际 p50/p95）。
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
EVAL_PREFIX = "memory:recall_cache_eval:"


def _pct(vals: list[float], p: int) -> float:
    s = sorted(vals)
    if not s:
        return 0.0
    return round(s[min(len(s) - 1, max(0, int(len(s) * p / 100.0) - 1))], 1)


def _make_retriever(dm, timings: defaultdict, calls: dict):
    from internal.service.memory.retriever import MemoryRetriever

    r = MemoryRetriever(digest_manager=dm)

    def wrap(name: str):
        orig = getattr(r, name)

        def wrapped(*a, **kw):
            t0 = time.perf_counter()
            try:
                return orig(*a, **kw)
            finally:
                timings[name] += (time.perf_counter() - t0) * 1000.0
                calls[name] += 1

        setattr(r, name, wrapped)

    for name in (
        "_eager_queries",
        "_embed_query",
        "_maybe_rerank",
        "_system2_deep_search",
        "_append_episode_recall",
        "_append_diary_recall",
        "_rewrite_extra_queries",
    ):
        if hasattr(r, name):
            wrap(name)
    return r


def _run_pass(
    *,
    label: str,
    tasks: list[dict],
    owner: str,
    dm,
    workers: int = 1,
) -> list[dict]:
    def one(task: dict) -> dict:
        with app.app_context():
            timings: defaultdict = defaultdict(float)
            calls: defaultdict = defaultdict(int)
            r = _make_retriever(dm, timings, calls)
            st: dict = {}
            t0 = time.perf_counter()
            try:
                ctx = r.retrieve_for_chat(
                    task["query"],
                    owner,
                    top_k=20,
                    max_chars=6000,
                    history=task["history"],
                    status=st,
                ) or ""
                err = None
            except Exception as exc:
                ctx, err = "", f"{type(exc).__name__}: {str(exc)[:120]}"
            ms = (time.perf_counter() - t0) * 1000.0
            return {
                "mode": task["mode"],
                "query": task["query"],
                "ms": ms,
                "covered": all(tok in ctx for tok in task["need_tokens"]),
                "lines": len([x for x in ctx.splitlines() if x.strip()]),
                "chars": len(ctx),
                "error": err,
                "timings_ms": {k: round(v, 1) for k, v in timings.items()},
                "calls": dict(calls),
            }

    t0 = time.perf_counter()
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            rows = list(pool.map(one, tasks))
    else:
        rows = [one(t) for t in tasks]
    print(f"[cache-bench] {label} n={len(rows)} wall={time.perf_counter() - t0:.1f}s", flush=True)
    return rows


def _summarize(rows: list[dict]) -> dict:
    n = max(len(rows), 1)
    lat = [r["ms"] for r in rows]
    by_mode: dict[str, dict] = {}
    for mode in sorted({r["mode"] for r in rows}):
        sub = [r["ms"] for r in rows if r["mode"] == mode]
        by_mode[mode] = {
            "n": len(sub),
            "p50_ms": _pct(sub, 50),
            "p95_ms": _pct(sub, 95),
            "covered": sum(1 for r in rows if r["mode"] == mode and r["covered"]),
        }
    stage_means = {}
    keys = sorted({k for r in rows for k in r["timings_ms"]})
    for k in keys:
        vals = [float(r["timings_ms"].get(k, 0.0)) for r in rows]
        stage_means[k] = round(statistics.mean(vals), 1)
    return {
        "n": len(rows),
        "retrieval_full": round(sum(1 for r in rows if r["covered"]) / n * 100, 1),
        "errors": [r["error"] for r in rows if r["error"]][:3],
        "p50_ms": _pct(lat, 50),
        "p95_ms": _pct(lat, 95),
        "mean_ms": round(statistics.mean(lat), 1),
        "max_ms": round(max(lat), 1),
        "by_mode": by_mode,
        "stage_mean_ms": stage_means,
    }


def _clear_eval_cache():
    try:
        redis = app.extensions.get("redis")
        if redis is None:
            return 0
        keys = list(redis.scan_iter(match=f"{EVAL_PREFIX}*"))
        if keys:
            redis.delete(*keys)
        return len(keys)
    except Exception:
        return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=str(OUT_DIR / "memopt_corpus.json"))
    ap.add_argument("--out", default=str(OUT_DIR / "recall_cache_benchmark.json"))
    ap.add_argument("--per-mode", type=int, default=3)
    args = ap.parse_args()

    corpus = json.loads(Path(args.corpus).read_text(encoding="utf-8"))
    landed = corpus["landed"]
    owner = corpus["owner_key"]
    import scripts.memory_eval.memory_system_benchmark as bench

    tasks = []
    seen: dict[str, int] = {}
    for t in bench.build_tasks(landed, args.per_mode):
        if seen.get(t["mode"], 0) < args.per_mode:
            tasks.append(t)
            seen[t["mode"]] = seen.get(t["mode"], 0) + 1

    from internal.service.memory import recall_cache
    from internal.config.memory_settings import settings

    orig_prefix = settings.recall_cache.key_prefix
    settings.recall_cache.key_prefix = EVAL_PREFIX

    stats: defaultdict = defaultdict(int)
    orig_get_qu = recall_cache.get_query_understanding
    orig_get_rr = recall_cache.get_rerank_scores

    def wrapped_get_qu(*a, **k):
        stats["qu_calls"] += 1
        v = orig_get_qu(*a, **k)
        if v is not None:
            stats["qu_hits"] += 1
        return v

    def wrapped_get_rr(*a, **k):
        stats["rerank_calls"] += 1
        documents = a[3] if len(a) > 3 else (k.get("documents") or [])
        stats["rerank_docs"] += len(documents)
        v = orig_get_rr(*a, **k)
        if v is not None:
            stats["rerank_hits"] += len(documents)
        return v

    recall_cache.get_query_understanding = wrapped_get_qu
    recall_cache.get_rerank_scores = wrapped_get_rr

    # 复用既有 EmbeddingsService.embed_query_cached：记录测试新增的 kb 查询向量键，
    # 测试结束只清理本次新增的键，不动其它会话已有缓存。
    kb_prefix = "kb_embed_query:v1:"
    before_kb_keys: set[bytes] = set()
    try:
        redis_for_cleanup = app.extensions.get("redis")
        if redis_for_cleanup is not None:
            before_kb_keys = set(redis_for_cleanup.scan_iter(match=f"{kb_prefix}*"))
    except Exception:
        before_kb_keys = set()

    out: dict = {"config": {"tasks": len(tasks), "corpus_size": len(landed)}}

    def _kb_new_keys() -> set[bytes]:
        try:
            redis_client = app.extensions.get("redis")
            if redis_client is None:
                return set()
            return set(redis_client.scan_iter(match=f"{kb_prefix}*")) - before_kb_keys
        except Exception:
            return set()

    def _drop_kb_new_keys() -> int:
        keys = _kb_new_keys()
        if not keys:
            return 0
        try:
            app.extensions.get("redis").delete(*keys)
        except Exception:
            pass
        return len(keys)

    from internal.service.embeddings_service import EmbeddingsService

    orig_embed_query_cached = EmbeddingsService.embed_query_cached

    def _uncached_embed_query(self, query: str, model_id=None):
        # cache_off 基线：绕过既有 embed_query_cached，复现改动前的逐次远程 embed。
        return self.embeddings.embed_query(query), self.embedding_dimension

    try:
        with app.app_context():
            from app.http import asgi_app as a
            from internal.service.memory.digest_manager import DigestManager

            dm = a._get_service(DigestManager)

            # 1) 关闭缓存基线（绕过新缓存 + 既有查询向量缓存，复现改动前）
            settings.recall_cache.enabled = False
            _clear_eval_cache()
            _drop_kb_new_keys()
            EmbeddingsService.embed_query_cached = _uncached_embed_query
            rows_off = _run_pass(label="cache_off", tasks=tasks, owner=owner, dm=dm)
            EmbeddingsService.embed_query_cached = orig_embed_query_cached
            out["cache_off"] = _summarize(rows_off)

            # 2) 开缓存冷启动（清空评测前缀 + 测试新增 query embedding 键，保证冷）
            settings.recall_cache.enabled = True
            cleared = _clear_eval_cache()
            cleared_kb = _drop_kb_new_keys()
            stats.clear()
            rows_cold = _run_pass(label="cache_on_cold", tasks=tasks, owner=owner, dm=dm)
            out["cache_on_cold"] = _summarize(rows_cold)
            out["cache_on_cold"]["cleared_keys_before"] = cleared
            out["cache_on_cold"]["cleared_kb_embedding_keys_before"] = cleared_kb
            out["cache_on_cold"]["kb_embedding_keys_created"] = len(_kb_new_keys())
            out["cache_on_cold"]["cache_stats"] = dict(stats)

            # 3) 开缓存热命中（query understanding / rerank / 既有 query embedding 均热）
            kb_before_warm = len(_kb_new_keys())
            stats.clear()
            rows_warm = _run_pass(label="cache_on_warm", tasks=tasks, owner=owner, dm=dm)
            out["cache_on_warm"] = _summarize(rows_warm)
            out["cache_on_warm"]["kb_embedding_keys_created_during_warm"] = (
                len(_kb_new_keys()) - kb_before_warm
            )
            out["cache_on_warm"]["cache_stats"] = dict(stats)

            # 逐题加速比（off vs warm 同一题）
            off_by_q = {r["query"]: r for r in rows_off}
            speedups = []
            for r in rows_warm:
                base = off_by_q.get(r["query"])
                if base and r["ms"] > 0:
                    speedups.append(base["ms"] / r["ms"])
            out["warm_vs_off"] = {
                "mean_speedup": round(statistics.mean(speedups), 2) if speedups else None,
                "min_speedup": round(min(speedups), 2) if speedups else None,
                "max_speedup": round(max(speedups), 2) if speedups else None,
                "p50_speedup": round(sorted(speedups)[len(speedups) // 2], 2) if speedups else None,
            }
            out["rows"] = {
                "off": rows_off,
                "cold": rows_cold,
                "warm": rows_warm,
            }

            # 4) 热点重复查询并发（先预热一条跨语言 + 一条追问；32 次/组，20 并发）
            hot_tasks = []
            for mode in ("crosslingual", "followup"):
                t = next((x for x in tasks if x["mode"] == mode), None)
                if t is not None:
                    hot_tasks.append(t)

            def _one_hot(task: dict) -> dict:
                with app.app_context():
                    from internal.service.memory.digest_manager import DigestManager as _DM
                    from internal.service.memory.retriever import MemoryRetriever as _MR

                    st: dict = {}
                    t0 = time.perf_counter()
                    try:
                        ctx = _MR(digest_manager=a._get_service(_DM)).retrieve_for_chat(
                            task["query"],
                            owner,
                            top_k=20,
                            max_chars=6000,
                            history=task["history"],
                            status=st,
                        ) or ""
                        err = None
                    except Exception as exc:
                        ctx, err = "", f"{type(exc).__name__}: {str(exc)[:100]}"
                    return {
                        "ms": (time.perf_counter() - t0) * 1000.0,
                        "covered": all(tok in ctx for tok in task["need_tokens"]),
                        "err": err,
                    }

            hot_out = {}
            for t in hot_tasks:
                # 预热该任务
                _one_hot(t)
                stats.clear()
                with ThreadPoolExecutor(max_workers=20) as pool:
                    hot_rows = list(pool.map(lambda _i, _t=t: _one_hot(_t), range(32)))
                lat = [r["ms"] for r in hot_rows]
                hot_out[t["mode"]] = {
                    "n": len(hot_rows),
                    "success_rate": round(sum(1 for r in hot_rows if r["covered"]) / len(hot_rows) * 100, 1),
                    "errors": [r["err"] for r in hot_rows if r["err"]][:3],
                    "p50_ms": _pct(lat, 50),
                    "p95_ms": _pct(lat, 95),
                    "max_ms": round(max(lat), 1),
                    "cache_stats": dict(stats),
                }
                print(f"[cache-bench] hot {t['mode']} {hot_out[t['mode']]}", flush=True)
            out["hot_concurrency"] = hot_out
    finally:
        recall_cache.get_query_understanding = orig_get_qu
        recall_cache.get_rerank_scores = orig_get_rr
        EmbeddingsService.embed_query_cached = orig_embed_query_cached
        settings.recall_cache.key_prefix = orig_prefix
        settings.recall_cache.enabled = True
        with app.app_context():
            _clear_eval_cache()
            _drop_kb_new_keys()

    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, ensure_ascii=False, indent=2))
    print("saved:", args.out, flush=True)


if __name__ == "__main__":
    main()
