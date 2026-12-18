"""用户模型预测的清洗约束（纯函数，无 IO）。

预测的价值是「能说出因为你说过 X」。所以四条硬约束必须由代码守住，
不能指望模型自觉：类型白名单、置信度门控、证据必须真实、label 长度。
"""

from __future__ import annotations

from internal.service.memory.user_model_predictor import (
    ACTION_FOLLOW_UP,
    ACTION_TYPES,
    MIN_CONFIDENCE,
    UserModelPredictor,
    sanitize_predictions,
    summarize_feedback,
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


def test_follow_up_action_reason_and_context_evidence_ids():
    raw = [
        {
            "action_type": ACTION_FOLLOW_UP,
            "label": "继续跟进会员增长项目",
            "confidence": 0.84,
            "evidence": ["[work:abc]", "recent:m9"],
            "reason": "工作项仍在运行且刚聊到进度",
        }
    ]
    assert ACTION_FOLLOW_UP in ACTION_TYPES
    out = sanitize_predictions(raw, valid_memory_ids=["work:abc", "recent:m9", "m1"])
    assert len(out) == 1
    assert out[0].action_type == "follow_up"
    assert out[0].evidence == ("work:abc", "recent:m9")
    assert out[0].reason == "工作项仍在运行且刚聊到进度"


def test_summarize_feedback_suppresses_muted_and_rejected_types():
    result = summarize_feedback(
        [
            ("remind", "not_useful", "dismissed"),
            ("suggest_content", None, "dismissed"),
            ("suggest_content", None, "dismissed"),
            ("check_status", "useful", "acted"),
            ("follow_up", None, "dismissed"),
        ]
    )
    assert result["suppressed_action_types"] == {"remind", "suggest_content"}
    assert result["suppress_all"] is False
    assert result["useful"]["check_status"] == 1

    muted = summarize_feedback([("remind", "mute_kind", "dismissed")])
    assert muted["suppress_all"] is True


def test_render_context_exposes_context_ids_and_feedback():
    signals = {
        "work_items": [
            {"id": "work:w1", "title": "会员增长周报", "summary": "等待数据",
             "state": "running", "kind": "chat_run"}
        ],
        "schedules": [
            {"id": "schedule:s1", "name": "每周复盘", "cron_humanized": "每周一",
             "next_run_at": None}
        ],
        "goals": [
            {"id": "goal:g1", "title": "上线新版本", "description": "",
             "target_date": "2027-01-01", "stale_days": 9}
        ],
        "recent_turns": [
            {"id": "recent:r1", "query": "周报还差哪块数据", "answer": "待补充"}
        ],
        "feedback": {
            "notes": ["remind:not_useful"],
            "suppressed_action_types": {"remind"},
        },
    }
    context, feedback = UserModelPredictor._render_context(signals)
    for token in ("work:w1", "schedule:s1", "goal:g1", "recent:r1", "9 天未推进"):
        assert token in context
    assert "已否决动作类型" in context and "remind" in feedback
