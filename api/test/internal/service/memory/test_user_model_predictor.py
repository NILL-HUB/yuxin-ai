"""用户模型预测的清洗约束（纯函数，无 IO）。

预测的价值是「能说出因为你说过 X」。所以四条硬约束必须由代码守住，
不能指望模型自觉：类型白名单、置信度门控、证据必须真实、label 长度。
"""

from __future__ import annotations

from internal.service.memory.user_model_predictor import (
    ACTION_TYPES,
    MIN_CONFIDENCE,
    sanitize_predictions,
)


VALID_IDS = ["m1", "m2", "m3"]


def test_accepts_valid_prediction_with_evidence():
    raw = [
        {
            "action_type": "remind",
            "label": "明天体检要空腹",
            "confidence": 0.82,
            "evidence": ["m1"],
        }
    ]
    out = sanitize_predictions(raw, valid_memory_ids=VALID_IDS)
    assert len(out) == 1
    assert out[0].action_type == "remind"
    assert out[0].evidence == ("m1",)


def test_rejects_fabricated_action_type():
    raw = [{"action_type": "buy_stock", "label": "x", "confidence": 0.9, "evidence": ["m1"]}]
    assert sanitize_predictions(raw, valid_memory_ids=VALID_IDS) == []
    assert "buy_stock" not in ACTION_TYPES


def test_rejects_low_confidence():
    raw = [
        {
            "action_type": "remind",
            "label": "可能有件事",
            "confidence": MIN_CONFIDENCE - 0.01,
            "evidence": ["m1"],
        }
    ]
    assert sanitize_predictions(raw, valid_memory_ids=VALID_IDS) == []


def test_rejects_fabricated_evidence():
    """证据 id 不在库里 = 模型在编理由，整条候选必须丢弃（不能只删证据）。"""
    raw = [
        {
            "action_type": "remind",
            "label": "明天体检",
            "confidence": 0.9,
            "evidence": ["m1", "m-fake"],
        }
    ]
    assert sanitize_predictions(raw, valid_memory_ids=VALID_IDS) == []


def test_rejects_empty_evidence():
    raw = [{"action_type": "remind", "label": "明天体检", "confidence": 0.9, "evidence": []}]
    assert sanitize_predictions(raw, valid_memory_ids=VALID_IDS) == []


def test_rejects_overlong_label():
    raw = [
        {
            "action_type": "remind",
            "label": "x" * 41,
            "confidence": 0.9,
            "evidence": ["m1"],
        }
    ]
    assert sanitize_predictions(raw, valid_memory_ids=VALID_IDS) == []


def test_dedupes_action_type_and_respects_limit():
    raw = [
        {"action_type": "remind", "label": "a", "confidence": 0.9, "evidence": ["m1"]},
        {"action_type": "remind", "label": "b", "confidence": 0.9, "evidence": ["m2"]},
        {"action_type": "check_status", "label": "c", "confidence": 0.7, "evidence": ["m3"]},
    ]
    out = sanitize_predictions(raw, valid_memory_ids=VALID_IDS, limit=2)
    assert [x.action_type for x in out] == ["remind", "check_status"]
    assert len(out) == 2


def test_non_list_payload_returns_empty():
    assert sanitize_predictions(None, valid_memory_ids=VALID_IDS) == []
    assert sanitize_predictions({"a": 1}, valid_memory_ids=VALID_IDS) == []


def test_evidence_with_brackets_is_normalized():
    """模型常输出 "[m1]"/"（m1）"——必须剥掉包装后匹配，而不是当成编造证据。"""
    raw = [
        {
            "action_type": "remind",
            "label": "明天体检",
            "confidence": 0.9,
            "evidence": ["[m1]", "（m2）"],
        }
    ]
    out = sanitize_predictions(raw, valid_memory_ids=VALID_IDS)
    assert len(out) == 1
    assert out[0].evidence == ("m1", "m2")
