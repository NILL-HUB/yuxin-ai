"""分段服务：事实台账合并与上限单测。"""
from types import SimpleNamespace

from internal.service.context_segment_service import (
    FACT_LEDGER_MAX_ITEMS,
    ContextSegmentService,
)


def _service() -> ContextSegmentService:
    return ContextSegmentService(db=SimpleNamespace())


def test_merge_facts_adds_and_overwrites_by_key():
    service = _service()
    conversation = SimpleNamespace(fact_ledger={})

    ledger = service.merge_facts(conversation, [{"key": "称呼", "value": "小王"}])
    assert ledger["items"] == [{"key": "称呼", "value": "小王"}]

    ledger = service.merge_facts(
        SimpleNamespace(fact_ledger=ledger), {"称呼": "老王", "偏好": "简洁"}
    )
    values = {item["key"]: item["value"] for item in ledger["items"]}
    assert values == {"称呼": "老王", "偏好": "简洁"}


def test_merge_facts_caps_item_count():
    service = _service()
    facts = {f"key-{i}": f"value-{i}" for i in range(FACT_LEDGER_MAX_ITEMS + 10)}

    ledger = service.merge_facts(SimpleNamespace(fact_ledger={}), facts)

    assert len(ledger["items"]) == FACT_LEDGER_MAX_ITEMS
    # 最新写入保留
    assert ledger["items"][-1]["key"] == f"key-{FACT_LEDGER_MAX_ITEMS + 9}"


def test_normalize_facts_drops_empty_and_truncates_value():
    pairs = ContextSegmentService._normalize_facts(
        [
            {"key": "", "value": "x"},
            {"key": "路径", "value": "y" * 500},
        ]
    )

    assert len(pairs) == 1
    assert pairs[0][0] == "路径"
    assert len(pairs[0][1]) == 200
