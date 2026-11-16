"""分段服务：事实台账合并与上限、分段触发、跨段召回、降级摘要单测。"""
from types import SimpleNamespace
from uuid import uuid4

from internal.service.context_segment_service import (
    FACT_LEDGER_MAX_ITEMS,
    ContextSegmentService,
    build_fallback_summary,
    decide_segment_close,
    estimate_batch_tokens,
    select_recalled_summaries,
)


def _service() -> ContextSegmentService:
    return ContextSegmentService(db=SimpleNamespace())


def _msg(query: str = "", answer: str = "", created_at=None):
    return SimpleNamespace(
        id=uuid4(), query=query, answer=answer, created_at=created_at
    )


def _seg(seq: int, summary: str):
    return SimpleNamespace(seq=seq, summary=summary)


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


# ---------------------------------------------------------------------------
# 分段触发：条数 / token / 时间三选一，0 表示关闭该条件
# ---------------------------------------------------------------------------
def test_decide_segment_close_by_message_count():
    decision = decide_segment_close(
        60, 100, 1, max_messages=60, max_tokens=8000, max_age_hours=24
    )
    assert decision.close is True
    assert decision.reason == "messages"


def test_decide_segment_close_by_tokens():
    decision = decide_segment_close(
        10, 8000, 1, max_messages=60, max_tokens=8000, max_age_hours=24
    )
    assert decision.close is True
    assert decision.reason == "tokens"


def test_decide_segment_close_by_age_requires_two_messages():
    single = decide_segment_close(
        1, 0, 48, max_messages=60, max_tokens=8000, max_age_hours=24
    )
    pair = decide_segment_close(
        2, 0, 48, max_messages=60, max_tokens=8000, max_age_hours=24
    )

    assert single.close is False
    assert pair.close is True
    assert pair.reason == "age"


def test_decide_segment_close_conditions_can_be_disabled():
    decision = decide_segment_close(
        999, 999999, 999, max_messages=0, max_tokens=0, max_age_hours=0
    )
    assert decision.close is False


def test_decide_segment_close_force_wins():
    decision = decide_segment_close(
        1, 0, 0, max_messages=60, max_tokens=8000, max_age_hours=24, force=True
    )
    assert decision.close is True
    assert decision.reason == "force"


def test_estimate_batch_tokens_counts_query_and_answer():
    messages = [_msg("你好", "你好呀"), _msg("再说一次", "好的")]
    assert estimate_batch_tokens(messages) > 0
    assert estimate_batch_tokens([]) == 0


# ---------------------------------------------------------------------------
# 跨段召回：按 query 相关度 + 新近度排序
# ---------------------------------------------------------------------------
def test_select_recalled_summaries_prefers_query_match():
    segments = [
        _seg(5, "视频导出参数与成片路径"),
        _seg(4, "报销单核对：打车超标准"),
        _seg(3, "资料库整理与文件归档"),
    ]

    picked = select_recalled_summaries("报销单金额是多少", segments, pick=1)

    assert picked == ["报销单核对：打车超标准"]


def test_select_recalled_summaries_falls_back_to_recency():
    segments = [
        _seg(5, "视频导出参数"),
        _seg(4, "报销单核对"),
        _seg(3, "资料库整理"),
    ]

    picked = select_recalled_summaries("", segments, pick=2)

    assert picked == ["视频导出参数", "报销单核对"]


def test_select_recalled_summaries_skips_empty_and_respects_pick():
    segments = [_seg(3, ""), _seg(2, "有效摘要 A"), _seg(1, "有效摘要 B")]

    assert select_recalled_summaries("", segments, pick=5) == ["有效摘要 A", "有效摘要 B"]
    assert select_recalled_summaries("", segments, pick=0) == []


# ---------------------------------------------------------------------------
# 降级摘要：摘要模型失败时仍能推进边界
# ---------------------------------------------------------------------------
def test_build_fallback_summary_keeps_recent_and_caps_length():
    messages = [_msg(f"问题{i}", f"答案{i}") for i in range(20)]

    summary = build_fallback_summary(messages, max_chars=200)

    assert len(summary) <= 200
    assert "问题19" in summary
    assert "问题0" not in summary


def test_build_fallback_summary_handles_empty_messages():
    assert build_fallback_summary([], max_chars=100) == ""
    assert build_fallback_summary([_msg("", "")], max_chars=100) == ""


# ---------------------------------------------------------------------------
# maybe_close_after_turn：配置触发 + 摘要失败降级（替身，不连库）
# ---------------------------------------------------------------------------
class _FakeQuery:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def limit(self, count):
        self._rows = self._rows[: int(count)]
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)


class _FakeSession:
    def __init__(self, conversations, messages):
        self._conversations = conversations
        self._messages = messages

    def query(self, model):
        name = getattr(model, "__name__", "")
        if name == "Conversation":
            return _FakeQuery(self._conversations)
        if name == "Message":
            return _FakeQuery(self._messages)
        return _FakeQuery([])


def _patch_close(monkeypatch, messages, cfg, *, summary="正常摘要"):
    from internal.service.global_control_config_service import (
        GlobalControlConfigService,
    )

    service = ContextSegmentService(
        db=SimpleNamespace(
            session=_FakeSession([SimpleNamespace(id=uuid4())], messages)
        )
    )
    monkeypatch.setattr(service, "latest_segment", lambda _cid: None)
    monkeypatch.setattr(service, "_summarize_batch", lambda *a, **k: summary)
    monkeypatch.setattr(service, "_extract_facts", lambda *a, **k: [])
    captured: dict = {}

    def _close(conversation, *, summary, facts, end_message_id, trigger="pressure"):
        captured.update(summary=summary, trigger=trigger)
        return SimpleNamespace(seq=1)

    monkeypatch.setattr(service, "close_segment", _close)
    monkeypatch.setattr(
        GlobalControlConfigService,
        "get_context_budget",
        classmethod(lambda _cls: cfg),
    )
    return service, captured


def _cfg(**overrides):
    base = {
        "segment_close_max_messages": 60,
        "segment_close_max_tokens": 8000,
        "segment_close_max_age_hours": 24,
        "summary_max_chars": 500,
    }
    base.update(overrides)
    return base


def test_maybe_close_triggers_by_message_threshold(monkeypatch):
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    messages = [_msg("问题", "回答", created_at=now) for _ in range(3)]
    service, captured = _patch_close(
        monkeypatch, messages, _cfg(segment_close_max_messages=3)
    )

    result = service.maybe_close_after_turn(uuid4())

    assert result is not None
    assert result["trigger"] == "messages"
    assert captured["summary"] == "正常摘要"


def test_maybe_close_degrades_when_summary_empty(monkeypatch):
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    messages = [_msg("问题", "回答", created_at=now) for _ in range(3)]
    service, captured = _patch_close(
        monkeypatch,
        messages,
        _cfg(segment_close_max_messages=3),
        summary="",
    )

    result = service.maybe_close_after_turn(uuid4())

    assert result is not None
    assert result["trigger"] == "degraded"
    assert captured["summary"]
    assert "问题" in captured["summary"]


def test_maybe_close_skips_below_threshold(monkeypatch):
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    messages = [_msg("问题", "回答", created_at=now) for _ in range(3)]
    service, captured = _patch_close(monkeypatch, messages, _cfg())

    assert service.maybe_close_after_turn(uuid4()) is None
    assert captured == {}


# ---------------------------------------------------------------------------
# context_text：预算紧张时召回段仍有独立预算；交接摘要可注入
# ---------------------------------------------------------------------------
def test_context_text_reserves_budget_for_recalled_segment(monkeypatch):
    segments = [
        SimpleNamespace(seq=2, summary="最新段" * 300),
        SimpleNamespace(seq=1, summary="早期：报销单金额 1280 元，供应商是 A 公司"),
    ]

    class _Session:
        def query(self, _model):
            return _FakeQuery(segments)

    service = ContextSegmentService(db=SimpleNamespace(session=_Session()))
    monkeypatch.setattr(
        service,
        "_render_memory_blocks",
        lambda _cid: ("", "【已确认的事实】\n- 称呼: 小雅"),
    )

    text = service.context_text(uuid4(), "报销单金额是多少", max_tokens=300)

    # 上一段摘要很长时，召回段仍保留（不会被尾部裁剪丢掉）。
    assert "报销单金额 1280" in text
    assert "上一段对话摘要" in text


def test_context_text_includes_handoff_summary(monkeypatch):
    class _Session:
        def query(self, _model):
            return _FakeQuery([])

    service = ContextSegmentService(db=SimpleNamespace(session=_Session()))
    monkeypatch.setattr(
        service,
        "_render_memory_blocks",
        lambda _cid: ("【轮换前的会话摘要】\n上一会话结论：预算 1280", ""),
    )

    text = service.context_text(uuid4(), "", max_tokens=300)

    assert "上一会话结论" in text
