"""记忆链路各模型延迟基准：分清「语言模型慢」还是「向量/重排慢」。

为什么需要（2026-11-14 用户提问）：主题聚合验收被「每簇 3–5 分钟」卡住，
但这句话把三种模型混在一起，无法判断该换哪个、加哪配额。分别计时：

- **LLM**（deepseek-v4.1-flash）：摘要 / 实体抽取 / 锚点 / 主题提炼
- **embedding**（SiliconFlow 1536）：单条 query、批量 documents（问法向量）
- **rerank**（BAAI/bge-reranker-v2-m3）：50 条候选一批

每项跑 `--rounds` 次取中位数（第一次常含连接建立，单独标注）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/bench_models.py --rounds 3
"""

from __future__ import annotations

import argparse
import statistics
import time

from app.http.app import app

TEXTS = [
    "用户每天午休20分钟，戴花王蒸汽眼罩；用户下午2点前必须回到工位。",
    "用户计划今年11月考PMP；用户计划每周至少刷两套模拟题。",
    "用户在学Python，用PyCharm跟Codecademy课程；用户每周日晚上写50行爬虫代码练手。",
    "用户早餐常在全家买鸡蛋火腿三明治，配一杯热美式，8点前到公司楼下取。",
    "用户周末喜欢去上海当代艺术博物馆看展；用户年卡花了200元。",
    "用户的车牌号是浙A12345，平时停在地库B2层。",
    "用户的商业保险保单号是 P20240517001，年缴 3800 元。",
    "用户的孩子生日是2019年3月14日，在青禾里幼儿园上中班。",
    "用户对青霉素G钠过敏，病历上已标注。",
    "用户的宽带账号是 hz20240815A7631，年费 1200 元。",
    "用户每天喝两杯咖啡，不超过 200mg 咖啡因。",
    "用户家的柯基叫豆豆，每天遛两次，每次 30 分钟。",
    "用户每月房租 4200 元，租约 2026 年 6 月到期。",
    "用户每周三晚上去健身房练胸，卧推 60 公斤。",
    "用户的眼镜度数是左眼 350 右眼 325，散光 75。",
    "用户的房贷利率 3.85%，每月 15 日还款。",
    "用户常用邮箱是 user2024@example.com，工作邮件用公司邮箱。",
    "用户的驾照档案编号是 3301xxxxxx，2027 年换证。",
    "用户家里无线网名字是 Home-5G，路由器是小米 AX3000。",
    "用户的社保卡号后 8 位是 20240815。",
]


def _bench(label: str, fn, *, rounds: int, warmup: bool = True) -> None:
    times = []
    if warmup:
        try:
            fn()
        except Exception as exc:
            print("%-22s WARMUP ERR %s" % (label, str(exc)[:70]), flush=True)
    for _ in range(max(rounds, 1)):
        t0 = time.perf_counter()
        try:
            fn()
        except Exception as exc:
            print("%-22s ERR %s" % (label, str(exc)[:70]), flush=True)
            return
        times.append((time.perf_counter() - t0) * 1000)
    print(
        "%-22s p50=%-8.0f max=%-8.0f n=%d"
        % (label, statistics.median(times), max(times), len(times)),
        flush=True,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--rerank-docs", type=int, default=50)
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.embeddings_service import EmbeddingsService
        from internal.service.memory.memory_anchor_service import MemoryAnchorService
        from internal.service.memory.reranker import MemoryReranker
        from internal.service.memory.consolidation_engine import ConsolidationEngine

        emb = a._get_service(EmbeddingsService).embeddings

        print("=== embedding（SiliconFlow 1536）===", flush=True)
        _bench("embed_query (1条)", lambda: emb.embed_query(TEXTS[0]), rounds=args.rounds)
        _bench(
            "embed_documents (10条)",
            lambda: emb.embed_documents(TEXTS[:10]),
            rounds=args.rounds,
        )

        print("\n=== rerank（bge-reranker-v2-m3）===", flush=True)
        reranker = MemoryReranker(max_candidates=args.rerank_docs, batch_size=50)
        docs = [t[:600] for t in (TEXTS * 5)[: args.rerank_docs]]
        _bench(
            "rerank %d 条" % args.rerank_docs,
            lambda: reranker._score_documents("用户的宽带账号是多少", docs, reranker._load_credentials() or {}),
            rounds=args.rounds,
        )

        print("\n=== LLM（deepseek-v4.1-flash）===", flush=True)
        from internal.service.memory.entity_extractor import MemoryEntityExtractor

        extractor = MemoryEntityExtractor()
        _bench(
            "generate_summary (1条)",
            lambda: extractor.generate_summary(TEXTS[0]),
            rounds=args.rounds,
            warmup=False,
        )
        _bench(
            "extract_entities (1条)",
            lambda: extractor.extract_entities_and_relations(TEXTS[0]),
            rounds=args.rounds,
            warmup=False,
        )

        anchor = MemoryAnchorService()
        _bench(
            "anchor.extract (1条)",
            lambda: anchor.extract(TEXTS[0]),
            rounds=args.rounds,
            warmup=False,
        )

        engine = ConsolidationEngine()
        members = [{"content": t} for t in TEXTS[:20]]
        _bench(
            "topic_summary (20条)",
            lambda: engine._extract_topic_summary(
                members, "2026-11-01T00:00:00+00:00", "2026-11-13T00:00:00+00:00"
            ),
            rounds=max(args.rounds - 1, 1),
            warmup=False,
        )

        print(
            "\n判读：聚合单簇成本 ≈ topic_summary + anchor.extract + embed_query(1)\n"
            "      召回单条成本 ≈ embed_query + rerank(候选数/50 批) + 改写 LLM(必要时)",
            flush=True,
        )


if __name__ == "__main__":
    main()
