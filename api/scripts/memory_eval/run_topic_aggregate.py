"""跑一次主题聚合并报告密度变化（验收用）。

为什么单独一个脚本：验收要拿「密度 219 的 500 条语料」验证「聚合后密度下降、
针召回回升」，而 `run_consolidation` 会串行跑完 13 个阶段（含多轮 LLM），
验收只需要 phase 1c 一个阶段。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/run_topic_aggregate.py \
        --email niah@niah500.local --min-span-days 0 --max-clusters 20
"""

from __future__ import annotations

import argparse
import math

from app.http.app import app


def _density(vectors: list[list[float]], threshold: float = 0.75) -> tuple[float, int, int]:
    n = len(vectors)
    if n < 2:
        return 0.0, 0, 0
    counts = [0] * n
    for i in range(n):
        vi = vectors[i]
        for j in range(i + 1, n):
            sim = sum(a * b for a, b in zip(vi, vectors[j]))
            if sim > threshold:
                counts[i] += 1
                counts[j] += 1
    counts.sort()
    return sum(counts) / n, counts[n // 2], counts[-1]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--min-span-days", type=float, default=0.0)
    ap.add_argument("--max-clusters", type=int, default=20)
    ap.add_argument("--min-cluster", type=int, default=5)
    ap.add_argument("--threshold", type=float, default=0.70)
    ap.add_argument(
        "--max-cluster-size",
        type=int,
        default=20,
        help="单簇成员上限。验收时调大（如 50）可把簇数压到 ~10 个，"
        "用 20 次 LLM 换一次完整验收（供应商慢时的取舍）",
    )
    args = ap.parse_args()

    with app.app_context():
        from internal.config.memory_settings import settings
        from internal.extension.database_extension import db
        from internal.service.memory.consolidation_engine import ConsolidationEngine
        from internal.service.memory.topic_aggregate import cluster_by_cosine
        from sqlalchemy import text

        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": args.email}
        ).scalar()
        if not acc_id:
            raise SystemExit("账号不存在: %s" % args.email)

        def load_vectors() -> list[list[float]]:
            rows = db.session.execute(
                text(
                    """SELECT e.embedding::text FROM user_memory um
                       JOIN user_memory_embedding_1536 e ON e.memory_id = um.id
                       WHERE um.owner_account_id=:o AND um.status='active'"""
                ),
                {"o": acc_id},
            ).fetchall()
            out = []
            for (raw,) in rows:
                v = [float(x) for x in str(raw).strip("[]").split(",")]
                norm = math.sqrt(sum(x * x for x in v)) or 1.0
                out.append([x / norm for x in v])
            return out

        before = load_vectors()
        mean0, p50_0, max0 = _density(before)
        print(
            "before: n=%d mean_neighbors=%.1f p50=%d max=%d"
            % (len(before), mean0, p50_0, max0),
            flush=True,
        )

        cfg = settings.consolidation.model_copy(
            update={
                "topic_min_span_days": args.min_span_days,
                "topic_max_clusters": args.max_clusters,
                "topic_min_cluster": args.min_cluster,
                "topic_similarity_threshold": args.threshold,
                "topic_max_cluster_size": args.max_cluster_size,
            }
        )
        engine = ConsolidationEngine(config=cfg)
        from internal.entity.memory_owner_entity import MemoryOwnerKey

        owner_key = MemoryOwnerKey.for_user(acc_id).to_key()
        result = engine._phase_topic_aggregate(owner_key)
        print("phase_result =", result, flush=True)

        db.session.remove()
        after = load_vectors()
        mean1, p50_1, max1 = _density(after)
        print(
            "after : n=%d mean_neighbors=%.1f p50=%d max=%d"
            % (len(after), mean1, p50_1, max1),
            flush=True,
        )
        print(
            "delta : n=%d  mean %.1f -> %.1f" % (len(after) - len(before), mean0, mean1),
            flush=True,
        )


if __name__ == "__main__":
    main()
