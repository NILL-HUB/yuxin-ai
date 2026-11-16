"""主页会话路由：指代检测、候选打分、决策矩阵单测（纯函数）。"""
from types import SimpleNamespace
from uuid import uuid4

from internal.service.home_session_router import (
    HomeSessionRouter,
    build_candidates,
    build_judge_prompt,
    decide_route,
    has_reference_marker,
    parse_judge_verdict,
    score_candidate,
)


def _candidate(conv_id: str, title: str, score: float = 1.0, updated_at: float = 0.0):
    return {
        "conversation_id": conv_id,
        "title": title,
        "recent_text": "",
        "summary": "",
        "score": score,
        "updated_at": updated_at,
    }


def test_has_reference_marker_detects_common_phrases():
    assert has_reference_marker("之前那个秋日穿搭的视频怎么样了") is True
    assert has_reference_marker("上次说的合同") is True
    assert has_reference_marker("继续搞报销单") is True
    assert has_reference_marker("帮我把这份合同总结成三条") is False
    assert has_reference_marker("视频导出完了吗") is True
    assert has_reference_marker("") is False


def test_score_candidate_prefers_title_over_body():
    query = "上次那个秋日穿搭视频"

    title_score = score_candidate(query, title="秋日穿搭视频")
    body_score = score_candidate(
        query, recent_text="导出 68%，预计还要 2 分钟"
    )

    assert title_score > body_score


def test_build_candidates_sorts_filters_and_limits():
    sessions = [
        {
            "conversation_id": "a",
            "title": "秋日穿搭视频",
            "recent_text": "",
            "summary": "",
            "updated_at": 100,
        },
        {
            "conversation_id": "b",
            "title": "报销单核对",
            "recent_text": "",
            "summary": "",
            "updated_at": 200,
        },
        {
            "conversation_id": "c",
            "title": "完全无关",
            "recent_text": "",
            "summary": "",
            "updated_at": 300,
        },
    ]

    candidates = build_candidates("上次那个秋日穿搭视频", sessions, limit=2)

    assert [item["conversation_id"] for item in candidates] == ["a"]
    assert candidates[0]["score"] > 0


def test_build_candidates_respects_limit():
    sessions = [
        {"conversation_id": str(i), "title": "视频脚本", "updated_at": i}
        for i in range(5)
    ]

    assert len(build_candidates("上次那个视频", sessions, limit=3)) == 3


def test_decide_route_no_marker_is_new():
    decision = decide_route(has_marker=False, candidates=[])
    assert decision.decision == "new"
    assert decision.reason == "no_reference"


def test_decide_route_marker_without_candidate_is_new():
    decision = decide_route(has_marker=True, candidates=[])
    assert decision.decision == "new"
    assert decision.reason == "no_candidate"


def test_decide_route_high_confidence_resume():
    candidates = [_candidate("conv-1", "秋日穿搭视频"), _candidate("conv-2", "视频脚本")]

    decision = decide_route(
        has_marker=True,
        candidates=candidates,
        llm_verdict={
            "decision": "resume",
            "conversation_id": "conv-1",
            "confidence": 0.93,
        },
    )

    assert decision.decision == "resume"
    assert decision.conversation_id == "conv-1"
    assert decision.confidence == 0.93


def test_decide_route_rejects_unknown_target():
    candidates = [_candidate("conv-1", "秋日穿搭视频")]

    decision = decide_route(
        has_marker=True,
        candidates=candidates,
        llm_verdict={
            "decision": "resume",
            "conversation_id": "made-up-id",
            "confidence": 0.99,
        },
    )

    assert decision.decision == "clarify"
    assert decision.reason == "target_not_in_candidates"


def test_decide_route_low_confidence_clarifies():
    candidates = [_candidate("conv-1", "秋日穿搭视频")]

    decision = decide_route(
        has_marker=True,
        candidates=candidates,
        llm_verdict={
            "decision": "resume",
            "conversation_id": "conv-1",
            "confidence": 0.4,
        },
    )

    assert decision.decision == "clarify"
    assert decision.candidates


def test_decide_route_missing_verdict_clarifies():
    candidates = [_candidate("conv-1", "秋日穿搭视频")]

    decision = decide_route(has_marker=True, candidates=candidates, llm_verdict=None)

    assert decision.decision == "clarify"
    assert decision.reason == "low_confidence_or_unavailable"


def test_decide_route_high_confidence_new():
    candidates = [_candidate("conv-1", "秋日穿搭视频")]

    decision = decide_route(
        has_marker=True,
        candidates=candidates,
        llm_verdict={"decision": "new", "confidence": 0.9},
    )

    assert decision.decision == "new"
    assert decision.reason == "llm_new"


def test_build_judge_prompt_lists_candidates():
    prompt = build_judge_prompt(
        "上次那个视频怎么样了",
        [
            {
                "conversation_id": "conv-1",
                "title": "秋日穿搭视频",
                "summary": "导出 68%",
            }
        ],
    )

    assert "只输出 JSON" in prompt
    assert "conv-1" in prompt
    assert "秋日穿搭视频" in prompt


def test_parse_judge_verdict_tolerates_code_fence():
    raw = (
        "```json"
        + chr(10)
        + '{"decision":"resume","conversation_id":"conv-1","confidence":0.9}'
        + chr(10)
        + "```"
    )

    verdict = parse_judge_verdict(raw)

    assert verdict["decision"] == "resume"
    assert verdict["conversation_id"] == "conv-1"


def test_parse_judge_verdict_returns_none_on_garbage():
    assert parse_judge_verdict("这不是 JSON") is None
    assert parse_judge_verdict("") is None


def test_resolve_without_marker_skips_lookup(monkeypatch):
    service = HomeSessionRouter(db=SimpleNamespace())
    calls = {"load": 0}

    def _load(*_args, **_kwargs):
        calls["load"] += 1
        return []

    monkeypatch.setattr(service, "_load_recent_sessions", _load)

    decision = service.resolve(
        SimpleNamespace(id=uuid4()), "帮我把这份合同总结成三条"
    )

    assert decision.decision == "new"
    assert decision.reason == "no_reference"
    assert calls["load"] == 0


def test_resolve_with_marker_and_high_confidence_resumes(monkeypatch):
    service = HomeSessionRouter(db=SimpleNamespace())
    candidates = [
        {
            "conversation_id": "conv-1",
            "title": "秋日穿搭视频",
            "recent_text": "",
            "summary": "导出 68%",
            "updated_at": 1,
        }
    ]
    monkeypatch.setattr(service, "_load_recent_sessions", lambda *_a, **_k: candidates)
    monkeypatch.setattr(
        service,
        "_llm_judge",
        lambda *_a, **_k: {
            "decision": "resume",
            "conversation_id": "conv-1",
            "confidence": 0.96,
        },
    )

    decision = service.resolve(
        SimpleNamespace(id=uuid4()), "上次那个秋日穿搭视频怎么样了"
    )

    assert decision.decision == "resume"
    assert decision.conversation_id == "conv-1"


def test_resolve_with_marker_and_no_judge_clarifies(monkeypatch):
    service = HomeSessionRouter(db=SimpleNamespace())
    candidates = [
        {
            "conversation_id": "conv-1",
            "title": "秋日穿搭视频",
            "recent_text": "",
            "summary": "",
            "updated_at": 1,
        }
    ]
    monkeypatch.setattr(service, "_load_recent_sessions", lambda *_a, **_k: candidates)
    monkeypatch.setattr(service, "_llm_judge", lambda *_a, **_k: None)

    decision = service.resolve(
        SimpleNamespace(id=uuid4()), "上次那个秋日穿搭视频怎么样了"
    )

    assert decision.decision == "clarify"
    assert decision.candidates
