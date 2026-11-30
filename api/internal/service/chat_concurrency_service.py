"""对话并发限流与排队位次（账号级，Redis 实现）。

## 为什么需要

实测（2026-11-30）：单轮对话中位 30.5s，Celery 4 个 worker。
吞吐 = 4 ÷ 30s ≈ 0.13 req/s。超出容量时**当前没有任何提示**——用户只看到转圈，
不知道要等多久，也不知道是不是卡死了。用户原话：「我中途都想关页面了」。

## 职责边界（只做两件事）

1. **单账号并发上限**：防止一个用户刷爆全部 worker（一人开 10 个标签页对话）。
2. **提供排队位次**：让前端能显示「前面还有 N 个」而不是干转圈。

**不做**：不负责会话内消息排队（那是 ``ChatQueueService``，按会话维度），
也不负责 Celery 队列调度（那是 Celery 自己）。三层各管一段，不重叠。

## 实现要点

- 用 Redis `SET NX` + TTL 的租约（lease）而不是简单计数器：进程崩溃时租约
  自动过期，不会永久占住名额（计数器需要额外的心跳清理才能做到）。
- 名额耗尽**不排队阻塞**（阻塞会占住 HTTP 连接），而是立刻返回「满了」，
  让前端显示位次并自行重试——这样服务端不会被慢客户端拖垮。
- TTL 取 15 分钟：覆盖最长正常对话；超长任务（视频渲染）走独立队列，
  不受本限流约束。
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any

logger = logging.getLogger(__name__)

ACCOUNT_ACTIVE_KEY_PREFIX = "chat:concurrency:acct:"
# 等待位次用同一把 key 的 zset（member=run_id，score=入队时间）
GLOBAL_WAITING_KEY = "chat:concurrency:waiting"

# 单账号默认并发上限（同一账号同时进行中的对话数）
#
# ⚠️ 必须明显高于用户的正常并行数：产品支持「同时干 ABCD 四件事」，
# 多会话并行是核心能力。这里只防「刷爆」，不限制正常使用。
DEFAULT_ACCOUNT_LIMIT = 12
# 租约 TTL：覆盖最长正常对话；进程崩溃也会在此时限后自动释放
DEFAULT_LEASE_TTL_SECONDS = 900


def _redis(redis_client: Any = None):
    if redis_client is not None:
        return redis_client
    from app.http.module import injector
    from redis import Redis

    return injector.get(Redis)


def _limit_from_config() -> int:
    """单账号并发上限（admin 可配，默认 2）。

    走 GlobalControlConfigService 的 runtime_limits 段——与其它运行时限额
    同源，管理端「全局控制配置」可改，不新增平行配置入口。
    """
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        value = GlobalControlConfigService.get_runtime_limit("chat_account_concurrency")
        if value and value > 0:
            return int(value)
    except Exception:
        logger.debug("读取单账号并发上限失败，用默认值", exc_info=True)
    return DEFAULT_ACCOUNT_LIMIT


def acquire_slot(
    account_id: str,
    run_id: str,
    *,
    limit: int | None = None,
    ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    redis_client: Any = None,
) -> tuple[bool, int]:
    """尝试占用一个并发名额。

    返回 ``(acquired, waiting_ahead)``：
    - ``acquired=True``：拿到名额，``waiting_ahead=0``；
    - ``acquired=False``：名额已满，``waiting_ahead`` 是当前排队人数（含自己在内
      之前的人数），供前端显示「前面还有 N 个」。

    实现：每个账号一个 zset（member=run_id, score=过期时间戳）。
    先清理过期成员，再看有效成员数是否达到上限。
    """
    client = _redis(redis_client)
    if client is None:
        return True, 0  # Redis 不可用时不阻断对话（fail-open）

    aid = str(account_id or "").strip()
    rid = str(run_id or "").strip() or str(uuid.uuid4())
    if not aid:
        return True, 0

    effective_limit = int(limit if limit and limit > 0 else _limit_from_config())
    key = f"{ACCOUNT_ACTIVE_KEY_PREFIX}{aid}"
    now = time.time()
    ttl = max(int(ttl_seconds), 60)

    try:
        # ⚠️ 必须原子：`zcard` 检查 + `zadd` 写入若分两条命令，并发请求会同时通过
        # 检查再一起写入 → 超额。实测（2026-11-30）：单账号 15 并发时接受了 13 个
        # （上限 12），正是这个竞态。
        # 用 Lua 在 Redis 端一次性完成「清理过期 → 计数 → 条件写入」。
        _ACQUIRE_LUA = """
        local key = KEYS[1]
        local now = tonumber(ARGV[1])
        local expire_at = tonumber(ARGV[2])
        local limit = tonumber(ARGV[3])
        local member = ARGV[4]
        redis.call('ZREMRANGEBYSCORE', key, 0, now)
        local active = redis.call('ZCARD', key)
        if active < limit then
            redis.call('ZADD', key, expire_at, member)
            redis.call('EXPIRE', key, ARGV[5])
            return 1
        end
        return 0
        """
        acquired = client.eval(_ACQUIRE_LUA, 1, key, now, now + ttl, effective_limit, rid, ttl + 60)
        if int(acquired or 0) == 1:
            return True, 0

        # 名额满：把等待者登记到全局等待 zset，返回位次
        client.zadd(GLOBAL_WAITING_KEY, {f"{aid}:{rid}": now})
        client.expire(GLOBAL_WAITING_KEY, 3600)
        client.zremrangebyscore(GLOBAL_WAITING_KEY, 0, now - 3600)
        rank = client.zrank(GLOBAL_WAITING_KEY, f"{aid}:{rid}")
        waiting_ahead = int(rank or 0)
        return False, waiting_ahead
    except Exception:
        logger.warning("并发限流检查失败，放行（fail-open）", exc_info=True)
        return True, 0


def release_slot(
    account_id: str,
    run_id: str,
    *,
    redis_client: Any = None,
) -> None:
    """释放并发名额（run 进入终态时调用）。幂等。"""
    client = _redis(redis_client)
    if client is None:
        return
    aid = str(account_id or "").strip()
    rid = str(run_id or "").strip()
    if not aid:
        return
    try:
        client.zrem(f"{ACCOUNT_ACTIVE_KEY_PREFIX}{aid}", rid)
        if rid:
            client.zrem(GLOBAL_WAITING_KEY, f"{aid}:{rid}")
    except Exception:
        logger.debug("释放并发名额失败（TTL 会兜底回收）", exc_info=True)


def refresh_slot(
    account_id: str,
    run_id: str,
    *,
    ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    redis_client: Any = None,
) -> None:
    """心跳续租：长任务运行中定期调用，避免租约过期被别的请求抢走名额。"""
    client = _redis(redis_client)
    if client is None:
        return
    aid = str(account_id or "").strip()
    rid = str(run_id or "").strip()
    if not aid or not rid:
        return
    try:
        client.zadd(
            f"{ACCOUNT_ACTIVE_KEY_PREFIX}{aid}",
            {rid: time.time() + max(int(ttl_seconds), 60)},
        )
    except Exception:
        logger.debug("并发名额续租失败（忽略）", exc_info=True)


def waiting_snapshot(*, redis_client: Any = None) -> dict:
    """当前并发快照（供巡检/前端展示）。"""
    client = _redis(redis_client)
    if client is None:
        return {"available": False}
    try:
        now = time.time()
        client.zremrangebyscore(GLOBAL_WAITING_KEY, 0, now - 3600)
        return {
            "available": True,
            "waiting_total": int(client.zcard(GLOBAL_WAITING_KEY) or 0),
            "limit_per_account": _limit_from_config(),
        }
    except Exception:
        return {"available": False}
