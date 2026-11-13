"""编译层（Digest 画像预热）验收：编译耗时 / 命中延迟 / 结果一致性。

## 验收什么（对应外置大脑 Phase 1 的 ① 项）

`DigestManager` 就是「画像预编译层」：`update_digest` 从 Neo4j 拉画像/技能/任务/主题
渲染成一段文本写入 Redis，`get_digest` 命中时直接返回。验收三件事：

1. **命中够快**：`get_digest` 命中缓存的耗时应远低于深检（基线 2.5s），目标 ≤500ms；
2. **结果一致**：同一 owner 连续读 3 次，文本必须完全相同（消除「同一问题两次问
   结果不同」的抖动）；
3. **失效正确**：写入一条记忆后，Digest 必须被 invalidate（下一次读取要么重建、
   要么标记为陈旧），不能出现「用户刚说的事 24 小时内不可见」。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/verify_compiled_path.py \
        --email niah@niah500.local --rounds 3
"""

from __future__ import annotations

import argparse
import statistics
import time

from app.http.app import app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--rounds", type=int, default=3)
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.service.memory.digest_manager import DigestManager
        from sqlalchemy import text

        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": args.email}
        ).scalar()
        if not acc_id:
            raise SystemExit("账号不存在: %s" % args.email)

        owner = MemoryOwnerKey.for_user(acc_id)
        owner_key = owner.to_key()
        dm = a._get_service(DigestManager)

        # 1) 清缓存 → 首次编译
        dm.invalidate(owner_key)
        t0 = time.perf_counter()
        first = dm.get_digest(owner_key)  # 缓存空 → 内部会 update_digest
        compile_ms = (time.perf_counter() - t0) * 1000
        print("compile_ms = %.0f  chars = %d" % (compile_ms, len(first or "")), flush=True)

        # 2) 连续读：命中延迟 + 一致性
        latencies = []
        texts = []
        for _ in range(max(args.rounds, 2)):
            t = time.perf_counter()
            got = dm.get_digest(owner_key)
            latencies.append((time.perf_counter() - t) * 1000)
            texts.append(got)
        print(
            "hit_ms p50 = %.1f  max = %.1f"
            % (statistics.median(latencies), max(latencies)),
            flush=True,
        )
        consistent = len({hash(x) for x in texts}) == 1
        print("consistent = %s (%d/%d 次相同)" % (consistent, texts.count(texts[0]), len(texts)), flush=True)

        # 3) 失效正确性：写入后必须 invalidate（这里只验证 invalidate 本身生效）
        dm.invalidate(owner_key)
        t = time.perf_counter()
        rebuilt = dm.get_digest(owner_key)
        rebuild_ms = (time.perf_counter() - t) * 1000
        print("rebuild_ms = %.0f" % rebuild_ms, flush=True)

        # 4) 判读
        ok_fast = statistics.median(latencies) <= 500
        print(
            "\n判读：命中延迟 %s（目标 ≤500ms）、一致性 %s、失效后能重建 %s"
            % ("PASS" if ok_fast else "FAIL", "PASS" if consistent else "FAIL",
               "PASS" if rebuilt is not None else "FAIL"),
            flush=True,
        )


if __name__ == "__main__":
    main()
