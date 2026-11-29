"""recall_stats 单元测试。

注意：实现以 **Redis 为权威**（跨 Celery/API 进程共享），进程内 deque 只是兜底。
测试必须显式把 `_redis()` 打成 None，否则会读到本地 Redis 里的真实运行样本
（2026-11-29 实测：断言 samples==0 时拿到线上真实样本）。

同时清理 Redis 中的统计键，避免测试自身污染开发环境的健康检查面板。
"""

import pytest

from internal.service.memory import recall_stats


@pytest.fixture(autouse=True)
def _isolate_stats(monkeypatch):
    """隔离：走进程内兜底，且清理真实的 Redis 统计键。"""
    client = recall_stats._redis()
    if client is not None:
        for key in (
            recall_stats._KEY_RECALL,
            recall_stats._KEY_WAIT,
            recall_stats._KEY_RERANK,
        ):
            try:
                client.delete(key)
            except Exception:
                pass
    monkeypatch.setattr(recall_stats, "_redis", lambda: None)
    recall_stats._samples.clear()
    recall_stats._wait_samples.clear()
    recall_stats._rerank_degraded = 0
    yield
    recall_stats._samples.clear()
    recall_stats._wait_samples.clear()
    recall_stats._rerank_degraded = 0


def test_snapshot_empty():
    snapshot = recall_stats.snapshot()
    assert snapshot["samples"] == 0
    assert snapshot["timeout_rate"] == 0.0


def test_snapshot_records_rates_and_percentiles():
    for i in range(10):
        recall_stats.record_recall(
            intent="general",
            duration_ms=100 + i * 10,
            timed_out=i >= 8,
            has_text=i % 2 == 0,
        )
    snapshot = recall_stats.snapshot()
    assert snapshot["samples"] == 10
    assert snapshot["timeout_rate"] == 0.2
    assert snapshot["empty_rate"] == 0.5
    assert snapshot["p50_ms"] > 0
    assert snapshot["by_intent"]["general"] == 10


def test_ring_buffer_caps_samples():
    for _ in range(recall_stats._MAX_SAMPLES + 50):
        recall_stats.record_recall(
            intent="general", duration_ms=10, timed_out=False, has_text=True
        )
    assert recall_stats.snapshot()["samples"] == recall_stats._MAX_SAMPLES


def test_rerank_degraded_counter_is_exposed_in_snapshot():
    """rerank 静默降级必须能在 /memory/health 上看到（否则降质不可观测）。"""
    recall_stats.record_recall(intent="factual", duration_ms=100.0, timed_out=False, has_text=True)

    assert recall_stats.snapshot()["rerank_degraded"] == 0
    recall_stats.record_rerank_degraded()
    recall_stats.record_rerank_degraded()
    assert recall_stats.snapshot()["rerank_degraded"] == 2


def test_wait_snapshot_separates_hidden_and_exhausted():
    """召回等待指标：hidden_ratio 高 = 被上游掩盖（用户无感）；exhausted = 被预算截断。"""
    # 三次：两次几乎瞬间返回（被掩盖）、一次吃满预算（被截断）
    recall_stats.record_recall_wait(recall_wait_ms=5.0, budget_s=6.0, deep_recall=False)
    recall_stats.record_recall_wait(recall_wait_ms=12.0, budget_s=6.0, deep_recall=True)
    recall_stats.record_recall_wait(recall_wait_ms=5900.0, budget_s=6.0, deep_recall=False)

    snap = recall_stats.wait_snapshot()

    assert snap["samples"] == 3
    assert snap["hidden_ratio"] == round(2 / 3, 3), "两条 <100ms 应算被掩盖"
    assert snap["exhausted_ratio"] == round(1 / 3, 3)
    assert snap["deep_recall_count"] == 1
    assert snap["wait_p50_ms"] > 0


def test_wait_snapshot_empty():
    snap = recall_stats.wait_snapshot()
    assert snap["samples"] == 0
    assert snap["hidden_ratio"] == 0.0


def test_redis_path_is_used_when_available(monkeypatch):
    """回归守卫：Redis 可用时必须写共享存储（跨进程可见），而非只写进程内。"""

    class _FakeRedis:
        def __init__(self):
            self.lists = {}
            self.counters = {}

        def lpush(self, key, value):
            self.lists.setdefault(key, []).insert(0, value)

        def ltrim(self, key, start, end):
            self.lists[key] = self.lists.get(key, [])[start : end + 1]

        def expire(self, key, ttl):
            return True

        def lrange(self, key, start, end):
            return list(self.lists.get(key, []))

        def incr(self, key):
            self.counters[key] = self.counters.get(key, 0) + 1
            return self.counters[key]

        def get(self, key):
            return self.counters.get(key)

        def delete(self, key):
            self.lists.pop(key, None)
            self.counters.pop(key, None)

    fake = _FakeRedis()
    monkeypatch.setattr(recall_stats, "_redis", lambda: fake)

    recall_stats.record_recall(intent="general", duration_ms=42.0, timed_out=False, has_text=True)

    assert fake.lists.get(recall_stats._KEY_RECALL), "样本必须写入 Redis 共享列表"
    assert recall_stats.snapshot()["samples"] == 1
    # 进程内兜底不应被同时写入（否则跨进程会重复计数）
    assert len(recall_stats._samples) == 0
