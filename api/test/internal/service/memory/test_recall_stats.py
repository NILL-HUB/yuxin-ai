from internal.service.memory import recall_stats


def test_snapshot_empty():
    recall_stats._samples.clear()
    snapshot = recall_stats.snapshot()
    assert snapshot["samples"] == 0
    assert snapshot["timeout_rate"] == 0.0


def test_snapshot_records_rates_and_percentiles():
    recall_stats._samples.clear()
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
    recall_stats._samples.clear()
    for i in range(recall_stats._MAX_SAMPLES + 50):
        recall_stats.record_recall(
            intent="general", duration_ms=10, timed_out=False, has_text=True
        )
    assert recall_stats.snapshot()["samples"] == recall_stats._MAX_SAMPLES


def test_rerank_degraded_counter_is_exposed_in_snapshot():
    """rerank 静默降级必须能在 /memory/health 上看到（否则降质不可观测）。"""
    recall_stats.reset_rerank_degraded()
    recall_stats.record_recall(intent="factual", duration_ms=100.0, timed_out=False, has_text=True)

    assert recall_stats.snapshot()["rerank_degraded"] == 0
    recall_stats.record_rerank_degraded()
    recall_stats.record_rerank_degraded()
    assert recall_stats.snapshot()["rerank_degraded"] == 2
    recall_stats.reset_rerank_degraded()


def test_wait_snapshot_separates_hidden_and_exhausted():
    """召回等待指标：hidden_ratio 高 = 被上游掩盖（用户无感）；exhausted = 被预算截断。"""
    from internal.service.memory import recall_stats

    recall_stats._wait_samples.clear()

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
    from internal.service.memory import recall_stats

    recall_stats._wait_samples.clear()
    snap = recall_stats.wait_snapshot()
    assert snap["samples"] == 0
    assert snap["hidden_ratio"] == 0.0
