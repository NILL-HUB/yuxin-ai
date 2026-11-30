"""账号级并发限流与排队位次。

## 为什么需要（2026-11-30 实测）

单轮对话中位 30.5s，Celery 4 worker → 吞吐 ≈ 0.13 req/s。
超出容量时**当前没有任何提示**，用户只看到转圈（原话「中途都想关页面了」）。
一个账号开 10 个标签页就能把全部 worker 刷满，挤掉其他所有人。

## 设计要点（本文件锁死）

1. **租约而非计数器**：进程崩溃时租约按 TTL 自动过期，不会永久占住名额。
2. **不阻塞排队**：名额满立刻返回 429 + 位次，不占住 HTTP 连接
   （阻塞式排队会被慢客户端拖垮服务端）。
3. **fail-open**：Redis/配置不可用时放行，限流故障不能阻断正常对话。
4. **释放挂在 `ChatRunService.finish`**：那是所有终态的单一收口点。
"""
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from internal.service import chat_concurrency_service as svc


def _fake_redis():
    """最小 zset 实现，够本模块用到的方法。"""
    store: dict[str, dict[str, float]] = {}

    client = MagicMock()
    client._store = store

    def zadd(key, mapping):
        store.setdefault(key, {}).update(mapping)
        return 1

    def zcard(key):
        return len(store.get(key, {}))

    def zrem(key, member):
        return 1 if store.get(key, {}).pop(member, None) is not None else 0

    def zremrangebyscore(key, low, high):
        bucket = store.get(key, {})
        doomed = [m for m, s in bucket.items() if float(low) <= s <= float(high)]
        for m in doomed:
            bucket.pop(m, None)
        return len(doomed)

    def zrank(key, member):
        bucket = store.get(key, {})
        if member not in bucket:
            return None
        ordered = sorted(bucket.items(), key=lambda kv: kv[1])
        return [m for m, _ in ordered].index(member)

    client.zadd.side_effect = zadd
    client.zcard.side_effect = zcard
    client.zrem.side_effect = zrem
    client.zremrangebyscore.side_effect = zremrangebyscore
    client.zrank.side_effect = zrank
    client.expire.return_value = True

    def eval_script(_script, _numkeys, key, now, expire_at, limit, member, _ttl):
        """模拟 acquire 的 Lua 逻辑（原子：本替身单线程执行）。"""
        bucket = store.setdefault(key, {})
        for m in [m for m, sc in bucket.items() if sc <= float(now)]:
            bucket.pop(m, None)
        if len(bucket) < int(limit):
            bucket[member] = float(expire_at)
            return 1
        return 0

    client.eval.side_effect = eval_script
    return client


def test_acquire_within_limit_succeeds():
    client = _fake_redis()
    ok, ahead = svc.acquire_slot("acct-1", "run-1", limit=2, redis_client=client)
    assert ok is True
    assert ahead == 0


def test_acquire_beyond_limit_rejected_with_position():
    """超出上限必须拒绝并给出位次（供前端显示「前面还有 N 个」）。"""
    client = _fake_redis()
    svc.acquire_slot("acct-1", "run-1", limit=2, redis_client=client)
    svc.acquire_slot("acct-1", "run-2", limit=2, redis_client=client)

    ok, ahead = svc.acquire_slot("acct-1", "run-3", limit=2, redis_client=client)

    assert ok is False
    assert ahead >= 0


def test_release_frees_slot():
    """释放后名额可被再次占用（幂等）。"""
    client = _fake_redis()
    svc.acquire_slot("acct-1", "run-1", limit=1, redis_client=client)
    ok, _ = svc.acquire_slot("acct-1", "run-2", limit=1, redis_client=client)
    assert ok is False, "上限 1，第二个应被拒"

    svc.release_slot("acct-1", "run-1", redis_client=client)
    ok, _ = svc.acquire_slot("acct-1", "run-2", limit=1, redis_client=client)
    assert ok is True, "释放后应能占用"

    # 重复释放不报错
    svc.release_slot("acct-1", "run-1", redis_client=client)
    svc.release_slot("acct-1", "run-1", redis_client=client)


def test_expired_lease_is_reclaimed():
    """进程崩溃留下的过期租约应被自动清理（不会永久占住名额）。"""
    import time

    client = _fake_redis()
    # 手工塞一个已过期的租约
    client.zadd(f"{svc.ACCOUNT_ACTIVE_KEY_PREFIX}acct-1", {"dead-run": time.time() - 999})
    ok, _ = svc.acquire_slot("acct-1", "run-new", limit=1, redis_client=client)
    assert ok is True, "过期租约应被清理，名额可用"


def test_refresh_extends_lease():
    """长任务可续租，避免运行中被抢走名额。"""
    import time

    client = _fake_redis()
    svc.acquire_slot("acct-1", "run-1", limit=1, ttl_seconds=60, redis_client=client)
    before = client._store[f"{svc.ACCOUNT_ACTIVE_KEY_PREFIX}acct-1"]["run-1"]
    svc.refresh_slot("acct-1", "run-1", ttl_seconds=600, redis_client=client)
    after = client._store[f"{svc.ACCOUNT_ACTIVE_KEY_PREFIX}acct-1"]["run-1"]
    assert after > before
    assert after >= time.time() + 500


def test_fail_open_when_redis_unavailable(monkeypatch):
    """Redis 故障时必须放行——限流不能阻断正常对话。"""

    def _boom(*_a, **_kw):
        raise RuntimeError("redis down")

    client = MagicMock()
    client.zremrangebyscore.side_effect = _boom
    client.zcard.side_effect = _boom

    ok, ahead = svc.acquire_slot("acct-1", "run-1", limit=1, redis_client=client)
    assert ok is True, "Redis 故障必须 fail-open"
    assert ahead == 0


def test_acquire_fail_open_when_redis_none(monkeypatch):
    """拿不到 Redis 客户端时放行。"""
    monkeypatch.setattr(svc, "_redis", lambda _c=None: None)
    ok, ahead = svc.acquire_slot("acct-1", "run-1", limit=1)
    assert ok is True
    assert ahead == 0


def test_empty_account_id_never_limits():
    """账号 id 缺失时不限流（避免因上游字段缺失误伤）。"""
    client = _fake_redis()
    ok, ahead = svc.acquire_slot("", "run-1", limit=1, redis_client=client)
    assert ok is True
    assert ahead == 0


def test_default_limit_supports_parallel_workloads():
    """默认并发上限必须支持「同时干 ABCD 四件事」这类并行使用。

    ⚠️ 回归守卫（2026-11-30 用户明确指出）：多会话并行是产品核心能力。
    我第一版把默认值设成 2，会直接砍掉并行能力——这是设计错误。
    默认值必须明显高于正常并行数（当前 12），限流只防刷爆、不限正常使用。
    """
    assert svc.DEFAULT_ACCOUNT_LIMIT >= 8, (
        f"默认并发上限 {svc.DEFAULT_ACCOUNT_LIMIT} 过低，会砍掉多会话并行能力"
    )


def test_allows_at_least_four_concurrent_conversations():
    """一个账号至少能同时跑 4 个对话（ABCD 四件事）。"""
    client = _fake_redis()
    for i in range(4):
        ok, _ = svc.acquire_slot(
            "acct-abcd", f"run-{i}", limit=svc.DEFAULT_ACCOUNT_LIMIT, redis_client=client
        )
        assert ok is True, f"第 {i + 1} 个并发对话被拒绝了，并行能力被砍"


def test_acquire_is_atomic_under_concurrency():
    """并发抢名额必须原子，不能超额（回归 2026-11-30 生产实测 bug）。

    ## 真实 bug

    单账号 15 并发请求 → 接受 13 个（上限 12）。根因是 `zcard` 检查与 `zadd`
    写入是两条独立 Redis 命令：15 个请求同时读到 `active=11 < 12`，
    然后一起写入 → 超额。

    ## 修复

    改用 Lua 脚本在 Redis 端原子执行「清理过期 → 计数 → 条件写入」。
    本测试用真实 Redis 语义的替身验证：并发下接受数**永不超过 limit**。
    """
    import threading

    lock = threading.Lock()
    store: dict[str, dict[str, float]] = {}

    class _AtomicRedis:
        """模拟 Redis：eval 里的 Lua 逻辑用 Python 实现，整体加锁（原子）。"""

        def eval(self, _script, _numkeys, key, now, expire_at, limit, member, _ttl):
            with lock:
                bucket = store.setdefault(key, {})
                for m in [m for m, s in bucket.items() if s <= now]:
                    bucket.pop(m, None)
                if len(bucket) < int(limit):
                    bucket[member] = expire_at
                    return 1
                return 0

        def zadd(self, *_a, **_kw):
            return 1

        def expire(self, *_a, **_kw):
            return True

        def zremrangebyscore(self, *_a, **_kw):
            return 0

        def zrank(self, *_a, **_kw):
            return 0

    client = _AtomicRedis()
    accepted: list[str] = []
    accepted_lock = threading.Lock()

    def fire(i: int) -> None:
        ok, _ = svc.acquire_slot(
            "acct-race", f"run-{i}", limit=12, redis_client=client
        )
        if ok:
            with accepted_lock:
                accepted.append(f"run-{i}")

    threads = [threading.Thread(target=fire, args=(i,)) for i in range(15)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(accepted) == 12, (
        f"并发下接受了 {len(accepted)} 个，应为 12（上限）——原子性失效"
    )
