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
