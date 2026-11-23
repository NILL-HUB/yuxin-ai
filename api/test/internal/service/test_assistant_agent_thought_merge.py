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
