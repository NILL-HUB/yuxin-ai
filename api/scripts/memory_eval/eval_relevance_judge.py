"""LLM 相关性判定的 A/B 实测（事实类提问补 diary 的收益）。

## 背景

嵌入模型对中文口语细粒度语义不够：「我女儿最近在玩什么」与「她多久玩一次拼板？」
的向量相似度低于与「帮我查快递单号」→ 目标进不了向量 top_k，rerank 也救不了。
修复思路是**一次 LLM 调用**（`MemoryRelevanceJudge`）从扩大后的候选池（50 条）里挑。

用户要求：收益高就保留，不高就回退。本脚本给出数据。

## 设计

- 测试集：真实账号（默认 NILL）的活跃日记 → 反向构造自然问法 + 目标关键词；
- A 组：`MemoryRetriever._DIARY_JUDGE_ENABLED = False`（相对分数门槛）；
- B 组：`= True`（LLM 判定）；
- 指标：命中率（目标是否进入召回文本）、平均延迟、平均注入长度。

用法（容器内，生产模式）::

    PYTHONPATH=/app/api python scripts/memory_eval/eval_relevance_judge.py \
        --email <account-email> [--cases 10]
"""

from __future__ import annotations

import argparse
import time

from app.http.app import app

#: 真实账号日记 → 反向构造的问法（query, 目标关键词）。目标关键词必须唯一可辨识。
CASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("我女儿最近在玩什么", ("恐龙拼图", "拼板")),
    ("我早上一般吃什么", ("水煮蛋", "蓝莓")),
    ("我上次订的酒店怎么样", ("千岛湖",)),
    ("我上周末带孩子去哪玩了", ("杭州动物园", "长颈鹿")),
    ("去厦门坐什么方便", ("高铁", "厦门")),
    ("我在研究什么咖啡器具", ("滤杯", "手冲")),
    ("我电动车哪里要修", ("后胎", "漏气")),
    ("幼儿园要交什么钱", ("春游费",)),
    ("家里孩子的餐椅是什么", ("折叠餐椅",)),
    ("我的快递到哪了", ("快递", "SF")),
)


def _run(retriever, owner_key: str, query: str) -> tuple[bool, float, int]:
    """跑一次完整召回，返回 (是否命中任一目标词, 延迟 ms, 注入字符数)。"""
    targets = next(t for q, t in CASES if q == query)
    started = time.time()
    text = str(retriever.retrieve_for_chat(query, owner_key, max_chars=2400) or "")
    elapsed = (time.time() - started) * 1000.0
    hit = any(k in text for k in targets)
    return hit, elapsed, len(text)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True, help="账号 email（必填，走真实数据）")
    ap.add_argument("--cases", type=int, default=len(CASES))
    args = ap.parse_args()

    with app.app_context():
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.service.memory.retriever import MemoryRetriever
        from sqlalchemy import text

        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": args.email}
        ).scalar()
        if not acc_id:
            raise SystemExit("账号不存在: %s" % args.email)
        owner_key = MemoryOwnerKey.for_user(acc_id).to_key()

        cases = CASES[: max(int(args.cases), 1)]
        retriever = MemoryRetriever()

        results: dict[str, list[tuple]] = {}
        for label, enabled in (("A_no_judge", False), ("B_judge", True)):
            MemoryRetriever._DIARY_JUDGE_ENABLED = enabled
            rows = []
            for query, _targets in cases:
                hit, ms, length = _run(retriever, owner_key, query)
                rows.append((query, hit, ms, length))
            results[label] = rows

        print("")
        print("query".ljust(24), "A(hit/ms)", "B(hit/ms)")
        for (query, a_hit, a_ms, _al), (_q, b_hit, b_ms, _bl) in zip(
            results["A_no_judge"], results["B_judge"]
        ):
            print(
                str(query)[:22].ljust(24),
                ("Y" if a_hit else "N") + f"/{a_ms:.0f}ms".ljust(8),
                ("Y" if b_hit else "N") + f"/{b_ms:.0f}ms",
            )

        for label in ("A_no_judge", "B_judge"):
            rows = results[label]
            hits = sum(1 for r in rows if r[1])
            avg_ms = sum(r[2] for r in rows) / len(rows)
            avg_len = sum(r[3] for r in rows) / len(rows)
            print(
                f"{label}: hit={hits}/{len(rows)} ({hits / len(rows) * 100:.0f}%) "
                f"avg={avg_ms:.0f}ms avg_chars={avg_len:.0f}"
            )


if __name__ == "__main__":
    main()
