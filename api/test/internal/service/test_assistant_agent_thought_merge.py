"""多智能体思考合并：同一事件 id 的「未打标 / 已打标」副本必须保留带 agent_id 的那份。

2026-11-24 实测：emitter 收集的进度事件未带 agent_id，SSE 帧带 agent_id（子代理归属），
按 id 去重时先到先得，结果落库 agent_id 全空 → 前端子代理卡没有明细、任务详情按钮消失。
"""
from __future__ import annotations

from types import SimpleNamespace

from internal.service.assistant_agent_service import AssistantAgentService


def _thought(thought_id: str, agent_id: str = "") -> SimpleNamespace:
    progress = {"event_id": thought_id, "stage": "tool"}
    if agent_id:
        progress["agent_id"] = agent_id
    return SimpleNamespace(id=thought_id, task_id=thought_id, tool_input={"progress": progress})


def test_merge_should_prefer_agent_stamped_duplicate():
    unstamped = _thought("e1")
    stamped = _thought("e1", agent_id="t1")

    merged = AssistantAgentService._merge_collected_thoughts([unstamped], [stamped])

    assert len(merged) == 1
    assert merged[0].tool_input["progress"]["agent_id"] == "t1"


def test_merge_should_keep_first_when_both_have_agent():
    first = _thought("e1", agent_id="t1")
    second = _thought("e1", agent_id="t2")

    merged = AssistantAgentService._merge_collected_thoughts([first], [second])

    assert merged[0].tool_input["progress"]["agent_id"] == "t1"


def test_merge_should_keep_order_and_unique_ids():
    merged = AssistantAgentService._merge_collected_thoughts(
        [_thought("e1"), _thought("e2")],
        [_thought("e2", agent_id="t1"), _thought("e3")],
    )

    assert [item.id for item in merged] == ["e1", "e2", "e3"]
    assert merged[1].tool_input["progress"]["agent_id"] == "t1"


# ---------------------------------------------------------------- 直答路径过程收集
def _sse_frame(event: str, payload: dict) -> str:
    import json

    return f"event: {event}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"


def test_collect_thought_from_frame_captures_progress_and_thought():
    """直答路径的过程帧必须能被收集成可落库事件。

    2026-12-04 AB 实测：一轮对话产生 90+ SSE 帧，但 direct_answer 路径的
    落库列表为空，最终只用「answer 合成 1 条伪 thought」兜底——刷新后过程卡、
    工具卡、产物画廊全部消失。收集器本身是好的，问题是直答分支根本没调用它。
    """
    sink: list = []
    AssistantAgentService._collect_thought_from_frame(
        _sse_frame(
            "agent_progress",
            {"id": "11111111-1111-1111-1111-111111111111", "task_id": "22222222-2222-2222-2222-222222222222", "tool": "web_search",
             "tool_input": {"progress": {"stage": "tool", "status": "success"}}},
        ),
        sink,
    )
    AssistantAgentService._collect_thought_from_frame(
        _sse_frame(
            "agent_thought",
            {"id": "33333333-3333-3333-3333-333333333333", "task_id": "22222222-2222-2222-2222-222222222222", "thought": "先查一下再回答"},
        ),
        sink,
    )

    assert len(sink) == 2
    assert {str(getattr(item, "id", "")) for item in sink} == {"11111111-1111-1111-1111-111111111111", "33333333-3333-3333-3333-333333333333"}
    assert getattr(sink[0], "tool", "") == "web_search"


def test_collect_thought_from_frame_ignores_non_process_events():
    """message / end / billing 等不是过程事件，不该进落库列表。"""
    sink: list = []
    for event in ("agent_message", "agent_end", "billing_delta", "ping"):
        AssistantAgentService._collect_thought_from_frame(
            _sse_frame(event, {"id": "44444444-4444-4444-4444-444444444444", "task_id": "22222222-2222-2222-2222-222222222222"}), sink
        )

    assert sink == []
