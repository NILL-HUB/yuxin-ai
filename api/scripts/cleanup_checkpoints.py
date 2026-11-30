#!/usr/bin/env python3
"""checkpoint 存量清理（运维工具，只删「已过期会话」的 checkpoint）。

## 为什么需要（2026-11-30 实测）

生产 Redis 8086 个 key 里 **4265 个是 `checkpoint_write:*`（53%）**，
TTL 约 2.5 天。`checkpoint_keep_last: 50`（每会话只留最近 N 个）在配置里
有定义、有类型声明，但**零个运行时读取点**——从未生效。

后果：单测试会话累积过 1000+ 个 checkpoint；10 个重度用户可打满 4G Redis。
（已记录为待决策项 B-1，本次先提供**不改变运行时行为**的运维清理手段。）

## 设计原则（安全第一）

- **只删「整会话都已不活跃」的 checkpoint**：以会话为单位判断，不按单个 key
  的年龄删——删掉某会话最新 checkpoint 会让它的「断点续跑」永久失效。
- **默认 dry-run**：不加 `--apply` 只报告将删多少，不动数据。
- 保护近期会话：默认只处理 `--max-idle-hours 72`（3 天）以上无更新的会话。

## 用法

    # 只看会删多少（安全）
    python scripts/cleanup_checkpoints.py

    # 真删
    python scripts/cleanup_checkpoints.py --apply

    # 更激进：1 天无更新就清
    python scripts/cleanup_checkpoints.py --apply --max-idle-hours 24
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# checkpoint key 形如：
#   checkpoint:conv:<conversation_id>:<agent>:<ns>:<checkpoint_id>
#   checkpoint_write:conv:<conversation_id>:<agent>:<ns>:<checkpoint_id>:<idx>
#   checkpoint_latest:conv:<conversation_id>:...
#   write_keys_zset:conv:<conversation_id>:...
_CONV_RE = re.compile(r"^[a-z_]+:conv:([0-9a-f-]{36})")


def _redis():
    import redis

    password = os.environ.get("REDIS_PASSWORD") or None
    return redis.from_url(
        os.environ.get("REDIS_URL", "redis://llmops-redis:6379/0"),
        password=password,
        decode_responses=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="真正删除（默认 dry-run）")
    parser.add_argument(
        "--max-idle-hours",
        type=float,
        default=72.0,
        help="只清理「该会话所有 checkpoint 都已超过 N 小时无更新」的会话（默认 72h）",
    )
    parser.add_argument(
        "--prefixes",
        default="checkpoint:,checkpoint_write:,checkpoint_latest:,write_keys_zset:",
        help="要清理的 key 前缀（逗号分隔）",
    )
    args = parser.parse_args()

    client = _redis()
    prefixes = tuple(p.strip() for p in args.prefixes.split(",") if p.strip())

    # 1) 按会话聚合所有 checkpoint key，并记录每会话「最新一条」的 idle 时长
    per_conv: dict[str, list[str]] = defaultdict(list)
    per_conv_max_ttl: dict[str, float] = {}
    scanned = 0
    matched = 0
    for prefix in prefixes:
        for key in client.scan_iter(match=f"{prefix}conv:*", count=2000):
            scanned += 1
            value = str(key)
            m = _CONV_RE.match(value)
            if not m:
                continue
            matched += 1
            conv_id = m.group(1)
            per_conv[conv_id].append(value)
            try:
                ttl = client.ttl(value)
            except Exception:
                ttl = -1
            # TTL 越大 = 越「新」（写入时设为固定窗口）。记录该会话最大的 TTL
            if ttl and ttl > 0:
                per_conv_max_ttl[conv_id] = max(per_conv_max_ttl.get(conv_id, 0), ttl)

    if not per_conv:
        print("未找到任何 checkpoint key。")
        return 0

    # 2) 用「会话 TTL 窗口」反推 idle：若配置窗口是 W 秒，TTL=t 表示写了 (W-t) 秒前
    #    这里不假设 W，改用保守判断：TTL 越小 = 越旧
    #    取所有会话里最大的 TTL 作为「最新会话」基准，差值即相对 idle。
    max_ttl_overall = max(per_conv_max_ttl.values()) if per_conv_max_ttl else 0
    idle_threshold_seconds = args.max_idle_hours * 3600

    stale_convs: list[tuple[str, int, float]] = []
    for conv_id, keys in per_conv.items():
        conv_max_ttl = per_conv_max_ttl.get(conv_id, 0)
        # 相对 idle：最新会话的 TTL 与其他会话 TTL 的差
        relative_idle = max(max_ttl_overall - conv_max_ttl, 0)
        if relative_idle >= idle_threshold_seconds:
            stale_convs.append((conv_id, len(keys), round(relative_idle / 3600, 1)))

    stale_convs.sort(key=lambda item: item[2], reverse=True)
    total_stale_keys = sum(n for _, n, _ in stale_convs)

    print(f"扫描 {scanned} 个 key，命中 {matched} 个（{len(per_conv)} 个会话）")
    print(f"最大 TTL（最新会话）: {max_ttl_overall}s ≈ {round(max_ttl_overall/3600,1)}h")
    print(f"判定阈值: 相对 idle ≥ {args.max_idle_hours}h")
    print(f"可清理会话: {len(stale_convs)} 个，涉及 {total_stale_keys} 个 key")
    if stale_convs:
        print("\n最近的 10 个待清理会话（conv_id | key 数 | 相对 idle 小时）:")
        for conv_id, n, hours in stale_convs[:10]:
            print(f"  {conv_id[:12]}  {n:>5} keys  {hours}h")

    if not args.apply:
        print("\n[dry-run] 未删除任何数据。加 --apply 执行。")
        return 0

    if not stale_convs:
        print("无需清理。")
        return 0

    # 3) 删除（分批 pipeline 提交，避免单次过大）
    deleted = 0
    batch: list[str] = []
    for conv_id, _n, _h in stale_convs:
        batch.extend(per_conv[conv_id])
        while len(batch) >= 500:
            chunk, batch = batch[:500], batch[500:]
            pipe = client.pipeline()
            for key in chunk:
                pipe.delete(key)
            pipe.execute()
            deleted += len(chunk)
    if batch:
        pipe = client.pipeline()
        for key in batch:
            pipe.delete(key)
        pipe.execute()
        deleted += len(batch)

    print(f"\n已删除 {deleted} 个 key（{len(stale_convs)} 个会话）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
