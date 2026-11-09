"""Embedding 模型 A/B：同一语料、同一 rerank，只换向量模型。

背景（2026-11-09）：当前 embedding 是 `BAAI/bge-m3`（SiliconFlow 免费档，1024 维）。
用户指出免费模型性能弱于 Qwen 系。本脚本做**离线对照**（不改库、不迁移）：

1. 把 3 个用户 × 200 条记忆的文本，分别用两个模型算向量；
2. 对 200 条 direct + 200 条 colloquial 问法，各自算查询向量；
3. 余弦取 top-40 → 用同一个 `bge-reranker-v2-m3` 重排 → top-5；
4. 统计「目标记忆是否进 top-5」。

注意：Qwen3-Embedding 官方建议查询侧加指令前缀（asymmetric），这里两种都测：
``qwen_raw``（裸查询）与 ``qwen_instruct``（带 Instruct 前缀）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/embedding_model_ab.py --per-kind 200
"""

from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
import numpy as np
from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
BASE = "https://api.siliconflow.cn/v1"
INSTRUCT = (
    "Instruct: 检索与该查询相关的用户长期记忆，包括偏好、习惯、身份与事件\nQuery: "
)


def _embed(key: str, model: str, texts: list[str], batch: int = 16) -> list[list[float]]:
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
                        time.sleep(0.8 * (attempt + 1))
                        continue
                    resp.raise_for_status()
                    data = resp.json()["data"]
                    # 必须按 index 排序：并发时返回顺序不保证与输入一致，
                    # 直接 extend 会让「向量与文本」错位。
                    data = sorted(data, key=lambda d: int(d.get("index", 0)))
                    vecs = [d["embedding"] for d in data]
                    break
                except Exception:
                    if attempt >= 3:
                        raise
                    time.sleep(0.8 * (attempt + 1))
            # 关键：批次失败必须**大声失败**，不能静默跳过——跳过会导致向量矩阵
            # 与 id 列表错位，表现为该模型检索准确率整体崩到 2%（2026-11-09 踩坑）。
            if vecs is None or len(vecs) != len(chunk):
                raise RuntimeError(
                    "embedding 批次失败 model=%s batch=%d got=%s"
                    % (model, i, None if vecs is None else len(vecs))
                )
            out.extend(vecs)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-kind", type=int, default=200)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--out", default=str(OUT_DIR / "embedding_model_ab.json"))
    args = ap.parse_args()
    t0 = time.perf_counter()

    corpus = json.loads((OUT_DIR / "scale_corpus_v2.json").read_text(encoding="utf-8"))
    mems = [m for p in corpus["personas"] for m in p["landed"]]
    owner_of = {m["memory_id"]: p["account_id"] for p in corpus["personas"] for m in p["landed"]}
    content = {m["memory_id"]: m["content"] for m in mems}

    qs_all = json.loads((OUT_DIR / "scale_queries_v21.json").read_text(encoding="utf-8"))
    picked = []
    for kind in ("direct", "colloquial"):
        picked.extend([q for q in qs_all if q["kind"] == kind][: args.per_kind])
    print("memories=%d queries=%d" % (len(mems), len(picked)), flush=True)

    with app.app_context():
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.reranker import MemoryReranker

        creds = LanguageModelService.get_provider_credentials(model_type="rerank")
        key = creds["api_key"]
        reranker = MemoryReranker(timeout_seconds=20)

        texts = [content[m["memory_id"]] for m in mems]
        ids = [m["memory_id"] for m in mems]

        spaces = {}
        for model in ("BAAI/bge-m3", "Qwen/Qwen3-Embedding-8B"):
            vecs = _embed(key, model, texts)
            mat = np.array(vecs, dtype="float32")
            mat = mat / (np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9)
            spaces[model] = {"mat": mat, "by_id": {mid: i for i, mid in enumerate(ids)}}
            print("embedded %s: %d (%.1fs)" % (model, len(vecs), time.perf_counter() - t0), flush=True)

        q_texts_raw = [q["query"] for q in picked]
        q_texts_ins = [INSTRUCT + q["query"] for q in picked]
        qv = {}
        for model in spaces:
            qv[(model, "raw")] = _embed(key, model, q_texts_raw)
            qv[(model, "instruct")] = _embed(key, model, q_texts_ins)
            print(
                "  %s: raw=%d instruct=%d (expect %d)"
                % (
                    model,
                    len(qv[(model, "raw")]),
                    len(qv[(model, "instruct")]),
                    len(q_texts_raw),
                ),
                flush=True,
            )
        print("query embedded (%.1fs)" % (time.perf_counter() - t0), flush=True)

        def work(pair):
            idx, item = pair
            q = item["query"]
            target = item["memory_id"]
            row = {"kind": item["kind"], "query": q}
            for model, space in spaces.items():
                for mode in ("raw", "instruct"):
                    bucket = qv[(model, mode)]
                    if idx >= len(bucket):  # 该批次 embedding 缺失（API 部分失败）
                        row["%s|%s" % (model.split("/")[-1], mode)] = False
                        continue
                    vec = np.array(bucket[idx], dtype="float32")
                    vec = vec / (np.linalg.norm(vec) + 1e-9)
                    sims = space["mat"] @ vec
                    top = np.argsort(-sims)[:40]
                    objs = []
                    for idx in top:
                        o = type("X", (), {})()
                        o.content = content[ids[idx]][:1000]
                        o.score = float(sims[idx])
                        o.metadata = {}
                        o.memory_id = ids[idx]
                        objs.append(o)
                    ranked = reranker.rerank(q, objs)[:5]
                    row["%s|%s" % (model.split("/")[-1], mode)] = target in [
                        x.memory_id for x in ranked
                    ]
            return row

        rows = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed(
                [pool.submit(work, pair) for pair in list(enumerate(picked))]
            ):
                rows.append(fut.result())

    def rate(sub, key_):
        return round(sum(1 for r in sub if r[key_]) / max(len(sub), 1) * 100, 1)

    keys = [k for k in rows[0] if k not in ("kind", "query")]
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
        "wall_seconds": round(time.perf_counter() - t0, 1),
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
