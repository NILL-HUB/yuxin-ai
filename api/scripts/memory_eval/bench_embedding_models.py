"""嵌入模型横向评测：模型池里的候选 × 查询侧是否加指令前缀。

## 为什么

2026-11-16 排查「问女儿在玩什么，召不到恐龙拼图」时发现两件事：
1. 模型池里有 **两个** embedding 模型：`BAAI/bge-m3`（1024 维，tier 0）与
   `Qwen/Qwen3-Embedding-8B`（1536 维，tier 1，当前在用）；
2. 代码里查询侧是**裸文本**——Qwen3-Embedding 是指令感知模型，官方用法要求
   查询侧带 `Instruct: ...\\nQuery: ...`（文档侧不需要），不加会损失检索精度。

本脚本把「模型 × 查询侧前缀」的组合全部跑一遍，用**目标记忆的排名**衡量，
而不是端到端召回（排除其他通道干扰）。

## 指标

- top1 / top3 / top5 命中率：目标记忆是否落在向量检索的前 N 名；
- 平均排名、平均相似度、平均延迟。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/bench_embedding_models.py \
        --email <account-email> [--limit-cases 15]
"""

from __future__ import annotations

import argparse
import math
import time

from app.http.app import app

#: (query, 目标关键词组)。目标是**真实记忆里的唯一事实**，命中任一关键词即算命中。
CASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("我女儿最近在玩什么", ("恐龙拼图", "拼板")),
    ("我早上一般吃什么", ("水煮蛋", "蓝莓")),
    ("我上次订的酒店怎么样", ("千岛湖",)),
    ("我上周末带孩子去哪玩了", ("杭州动物园", "长颈鹿")),
    ("去厦门坐什么方便", ("高铁", "厦门")),
    ("我家孩子出门带什么", ("折叠餐椅",)),
    ("我在研究哪条线路", ("高铁", "厦门", "千岛湖")),
    ("我每天几点写周报", ("周五", "17:00")),
    ("我开什么车", ("Tesla", "Model Y")),
    ("我看新闻喜欢什么形式", ("三条摘要", "深度解读")),
)

#: Qwen3-Embedding 官方推荐的查询指令（中文任务描述）。
QWEN_INSTRUCT = "给定用户的生活类问题，检索能回答它的个人记忆片段"
QWEN_PREFIX = f"Instruct: {QWEN_INSTRUCT}\nQuery: "
#: bge-m3 官方不要求指令，但实测「中文任务描述前缀」是否有帮助。
BGE_PREFIX = "为这个句子生成表示以用于检索相关文章："

_MODELS: tuple[tuple[str, str, int], ...] = (
    ("BAAI/bge-m3", "bge-m3", 1024),
    ("Qwen/Qwen3-Embedding-8B", "qwen3-8b", 1536),
)


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--limit-cases", type=int, default=len(CASES))
    args = ap.parse_args()

    with app.app_context():
        from internal.extension.database_extension import db
        from internal.service.language_model_service import LanguageModelService
        from openai import OpenAI
        from sqlalchemy import text

        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": args.email}
        ).scalar()
        if not acc_id:
            raise SystemExit("账号不存在: %s" % args.email)

        # 记忆语料：该账号所有 active 记忆（不区分类型：真实检索也是混着的）
        memories = db.session.execute(
            text(
                "SELECT id::text, content FROM user_memory "
                "WHERE status='active' AND owner_account_id = :a AND coalesce(content,'') <> ''"
            ),
            {"a": acc_id},
        ).fetchall()
        corpus = [(str(r[0]), str(r[1])) for r in memories]
        print(f"corpus={len(corpus)}")

        creds = LanguageModelService.get_provider_credentials(model_type="embedding") or {}
        client = OpenAI(
            api_key=creds.get("api_key") or "",
            base_url=creds.get("base_url") or "https://api.siliconflow.cn/v1",
        )

        def embed(model: str, texts: list[str], dim: int) -> list[list[float]]:
            out: list[list[float]] = []
            for i in range(0, len(texts), 32):
                batch = texts[i : i + 32]
                kwargs = {"model": model, "input": batch}
                # bge-m3 固定 1024 维、不接受 dimensions（实测 400/20015）；
                # Qwen3 支持 MRL 截断，按配置维度请求。
                if "Qwen" in model:
                    kwargs["dimensions"] = dim
                resp = client.embeddings.create(**kwargs)
                out.extend([d.embedding for d in resp.data])
            return out

        cases = CASES[: max(int(args.limit_cases), 1)]
        results: list[dict] = []

        for model, label, dim in _MODELS:
            print(f"\n=== {model} (dim={dim}) ===", flush=True)
            for prefix_name, prefix in (("raw", ""), ("instruct", None)):
                # Qwen 用官方指令；bge 用中文任务前缀；"raw" 都不加
                if prefix is None:
                    prefix = QWEN_PREFIX if "Qwen" in model else BGE_PREFIX
                started = time.time()
                try:
                    doc_vecs = embed(model, [c for _i, c in corpus], dim)
                except Exception as exc:  # noqa: BLE001
                    print(f"  {prefix_name}: 文档嵌入失败 {type(exc).__name__}: {exc}")
                    continue
                rows = []
                for query, targets in cases:
                    try:
                        qv = embed(model, [prefix + query], dim)[0]
                    except Exception as exc:  # noqa: BLE001
                        print(f"  {prefix_name}: query 嵌入失败 {exc}")
                        continue
                    sims = [(_cosine(qv, dv), cid, content) for dv, (cid, content) in zip(doc_vecs, corpus)]
                    sims.sort(key=lambda x: x[0], reverse=True)
                    rank = None
                    best = None
                    for idx, (sim, _cid, content) in enumerate(sims, 1):
                        if any(t in content for t in targets):
                            rank = idx
                            best = sim
                            break
                    rows.append((query, rank, best))
                elapsed = time.time() - started
                hit1 = sum(1 for _q, r, _s in rows if r == 1)
                hit3 = sum(1 for _q, r, _s in rows if r and r <= 3)
                hit5 = sum(1 for _q, r, _s in rows if r and r <= 5)
                ranks = [r for _q, r, _s in rows if r]
                avg_rank = sum(ranks) / len(ranks) if ranks else 0.0
                avg_sim = sum(s for _q, _r, s in rows if s is not None) / max(len(rows), 1)
                print(
                    f"  {prefix_name:9s} top1={hit1}/{len(rows)} top3={hit3} top5={hit5} "
                    f"avg_rank={avg_rank:.1f} avg_sim={avg_sim:.3f} {elapsed:.0f}s"
                )
                for q, r, s in rows:
                    if r is None or r > 5:
                        print(f"      miss: {q} rank={r} sim={s if s is None else round(s, 3)}")
                results.append(
                    {
                        "model": label,
                        "prefix": prefix_name,
                        "hit1": hit1,
                        "hit3": hit3,
                        "hit5": hit5,
                        "avg_rank": avg_rank,
                        "avg_sim": avg_sim,
                        "secs": elapsed,
                    }
                )

        print("\n=== summary ===")
        print("model      prefix    top1  top3  top5  avg_rank  avg_sim")
        for r in results:
            print(
                f"{r['model']:10s} {r['prefix']:9s} {r['hit1']:>4}  {r['hit3']:>4}  {r['hit5']:>4}"
                f"  {r['avg_rank']:>8.1f}  {r['avg_sim']:.3f}"
            )


if __name__ == "__main__":
    main()
