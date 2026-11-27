"""主题摘要缓存 key 的稳定性（并发聚合与增量复用的基础）。"""

from internal.service.memory.consolidation_engine import _topic_summary_cache_key


def test_cache_key_is_order_independent():
    left = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    right = [{"id": "c"}, {"id": "a"}, {"id": "b"}]

    assert _topic_summary_cache_key(left, "s", "e") == _topic_summary_cache_key(
        right, "s", "e"
    )


def test_cache_key_changes_with_members_or_window():
    base = [{"id": "a"}]
    key = _topic_summary_cache_key(base, "s", "e")

    assert key != _topic_summary_cache_key([{"id": "b"}], "s", "e")
    assert key != _topic_summary_cache_key(base, "s2", "e")
    assert key != _topic_summary_cache_key(base, "s", "e2")
    assert key.startswith("memory:topic_summary:")
