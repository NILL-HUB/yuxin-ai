"""记忆双维度（日记 / 长期）守卫用例（2026-10-19）。

用户要求：记忆拆成两个维度——
1. **日记**：记录「今天用户干了什么」（摘要型流水，不参与常规召回，有留存期）；
2. **长期记忆**：只收「核心、高价值、高显式」的内容（事实/偏好/目标/高显著事件）。

历史缺陷（本次修复）：
- 每条回复的摘要写成 `episode_summary`：PG 与图类型不一致，且作为热态 Episode
  被 1.2 加权召回（实测「上海天气」召回 3 条历史问答摘要）；
- 寒暄/空轮次也跑 4 次 LLM 评分；
- 定时任务执行写入用户长期记忆。
"""
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.model.memory_models import EventSource, MemoryEvent, WritePath
from internal.service.memory.memory_write_service import MemoryWriteService
from internal.service.memory.policy_router import ConversationIntent, PolicyRouter
from internal.service.memory.salience_scorer import SalienceScorer


# ── 写入路由：显式 → 长期；其余 → 日记 ───────────────────────────────────

def test_route_high_salience_is_long_term_regardless_of_explicitness():
    scorer = SalienceScorer(redis_client=SimpleNamespace())
    assert scorer.route(0.8, explicit=False) is WritePath.FULL


def test_route_explicit_statement_goes_to_long_term_summary():
    scorer = SalienceScorer(redis_client=SimpleNamespace())
    assert scorer.route(0.5, explicit=True) is WritePath.SUMMARY


def test_route_non_explicit_goes_to_diary_not_long_term():
    scorer = SalienceScorer(redis_client=SimpleNamespace())
    assert scorer.route(0.5, explicit=False) is WritePath.DIARY


def test_route_low_scores_reject():
    """非显式低分不再有 SKETCH 档：低于 summary 直接拒绝（不进记忆）。"""
    scorer = SalienceScorer(redis_client=SimpleNamespace())
    assert scorer.route(0.2, explicit=False) is WritePath.REJECT
    assert scorer.route(0.1, explicit=False) is WritePath.REJECT
    # 显式陈述只要过了最低采纳线就记要点，不能被"不显著"丢掉
    assert scorer.route(0.2, explicit=True) is WritePath.SUMMARY


# ── 零成本门控：寒暄不触发 4 次 LLM ─────────────────────────────────────

def _event(query: str, answer: str = "") -> MemoryEvent:
    return MemoryEvent(
        event_id=uuid4(),
        timestamp=datetime.now(UTC),
        source=EventSource.USER_MESSAGE,
        content=f"User: {query}\nAssistant: {answer}",
        context_messages=[],
        metadata={"query": query, "answer": answer},
        session_id=str(uuid4()),
        user_id=str(uuid4()),
    )


def _service(*, ledger_writer=None) -> MemoryWriteService:
    return MemoryWriteService(
        salience_scorer=SimpleNamespace(),
        ledger_writer=ledger_writer or SimpleNamespace(),
        embeddings_service=SimpleNamespace(),
        entity_extractor=SimpleNamespace(),
        explicit_detector=SimpleNamespace(),
        conflict_resolver=SimpleNamespace(),
    )


def test_trivial_turn_detected_for_greetings_only():
    service = _service()
    assert service._is_trivial_turn(_event("你好", "你好呀")) is True
    assert service._is_trivial_turn(_event("谢谢", "不客气")) is True
    assert service._is_trivial_turn(_event("帮我把视频剪一下", "好的")) is False
    # 长回答即使提问是寒暄也不拦（可能包含实质内容）
    assert service._is_trivial_turn(_event("你好", "x" * 100)) is False


def test_trivial_turn_is_rejected_without_calling_salience():
    class _Boom:
        def __getattr__(self, name):
            raise AssertionError(f"寒暄轮不应触达 {name}")

    service = _service()
    service.salience_scorer = _Boom()
    result = service.write_from_event(_event("你好", "你好"))
    assert result["status"] == "skipped"
    assert result["reason"] == "trivial_turn"


# ── 定时任务：只写日记，不写长期 ──────────────────────────────────────────

def test_scheduled_run_writes_diary_only(monkeypatch):
    calls = {}

    class _Ledger:
        def write_diary_path(self, *, event, content, owner_key=None, **kwargs):
            calls["diary"] = content
            return {"memory_id": "m1", "diary_node_id": "n1", "day": "2026-10-19"}

        def __getattr__(self, name):
            raise AssertionError(f"定时任务不应触达长期写入 {name}")

    service = _service(ledger_writer=_Ledger())
    service._invalidate_digest_cache = staticmethod(lambda *a, **k: None)
    result = service.write_from_event(
        _event("检查系统运行状态", "一切正常"),
        allow_long_term=False,
    )
    assert result["status"] == "diary"
    assert "检查系统运行状态" in calls["diary"]


def test_points_fallback_prefers_user_query():
    """摘要为空时兜底优先用户原话，不能把助手解释当作记忆要点。"""
    event = _event("我的项目代号是晨光", "好的，已记住并会一直用这个代号。")
    assert MemoryWriteService._points_fallback(event) == "我的项目代号是晨光"


def test_diary_line_parses_dialogue_without_metadata():
    """没有 metadata.query/answer 时也要从 content 里还原"用户问/助手答"。"""
    calls = {}

    class _Ledger:
        def write_diary_path(self, *, event, content, owner_key=None, **kwargs):
            calls["diary"] = content
            return {"memory_id": "m1", "diary_node_id": "n1", "day": "2026-10-19"}

    service = _service(ledger_writer=_Ledger())
    event = MemoryEvent(
        event_id=uuid4(),
        timestamp=datetime.now(UTC),
        source=EventSource.USER_MESSAGE,
        content="User: 帮我把表格按金额排序\nAssistant: 已按金额降序排好。",
        context_messages=[],
        metadata={},
        session_id=str(uuid4()),
        user_id=str(uuid4()),
    )

    service._write_diary(event)

    # 2026-11-15：日记只记用户侧（助手回答不进记忆——它是生成结果，
    # 注入 system prompt 后模型会复述成「我记得你之前提到过：用户：…；助手：…」）
    assert calls["diary"] == "用户问过：帮我把表格按金额排序"
    assert "助手" not in calls["diary"]


# ── 召回视图：时间/回顾类看日记 ─────────────────────────────────────────

def _intent(intent: ConversationIntent):
    return SimpleNamespace(intent=intent, confidence=0.9)


def test_temporal_and_reflection_views_include_diary():
    router = PolicyRouter(llm_available=False)
    temporal = router.select_views(_intent(ConversationIntent.TEMPORAL), "u1")
    reflection = router.select_views(_intent(ConversationIntent.REFLECTION), "u1")
    assert "diary" in temporal
    assert "diary" in reflection


def test_factual_view_does_not_include_diary():
    """事实型提问不应把日记（活动流水）当事实来源——这正是之前的污染点。"""
    router = PolicyRouter(llm_available=False)
    assert "diary" not in router.select_views(_intent(ConversationIntent.FACTUAL), "u1")


# ── 日记的时间窗 ─────────────────────────────────────────────────────────

def test_time_window_resolves_from_query_words():
    from internal.service.memory.policy_router import resolve_time_window_days

    assert resolve_time_window_days("我今天做了什么") == 1
    assert resolve_time_window_days("昨天干了什么") == 2
    assert resolve_time_window_days("上周做了什么") == 7
    assert resolve_time_window_days("我喜欢什么") is None
