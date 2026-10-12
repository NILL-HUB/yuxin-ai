"""单智能体执行器 / 直接回答执行器的用户面进度接线。

覆盖：任务拆解卡不再由执行器发静态快照（单一生产者 = todo 工具，见
user_progress 的 plan 系列构造）与 AGENT_PROGRESS 的 SSE 放行，以及
direct_answer 路径工具进度的 running → success/error。
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.core.agent.user_progress import (
    ProgressStatus,
    build_tool_progress_thought,
)
from internal.service.executors.direct_answer_executor import DirectAnswerExecutor
from internal.service.executors.single_agent_executor import SingleAgentExecutor


def _parse_payload(sse_event):
    return json.loads(sse_event.split("data:", 1)[1].strip())


def _conv():
    return SimpleNamespace(id=uuid4())


def _msg():
    return SimpleNamespace(id=uuid4())


def _routing_decision():
    return {
        "execution_mode": "single_agent_with_tools",
        "task_plan_summary": {
            "agents": [
                {"task_id": "t1", "title": "资料检索"},
                {"task_id": "t2", "title": "内容撰写"},
            ]
        },
    }


class TestSingleAgentPlanProgress:
    def test_no_static_plan_snapshot_streamed(self):
        """任务拆解卡单一生产者 = todo 工具：执行器不再发静态 plan 快照。

        历史缺陷（2026-10-12）：指挥官计划被发成一张永远停在「待执行」的卡片，
        与 todo 镜像形成两张卡的平行机制。
        """
        executor = SingleAgentExecutor(agent_class=MagicMock(), llm=MagicMock())
        message = _msg()

        with patch(
            "internal.service.executors.single_agent_executor.AgentTaskExecutor"
        ), patch(
            "internal.service.executors.single_agent_executor.ExecutionCoordinatorService"
        ) as coordinator_class:
            coordinator_class.return_value.execute.return_value = []
            events = list(executor.execute(
                query="帮我调研并写报告",
                conversation=_conv(),
                message=message,
                execution_mode="single_agent_with_tools",
                routing_decision=_routing_decision(),
            ))

        assert [
            e for e in events
            if e.startswith("event: agent_progress") and '"stage": "plan"' in e
        ] == []

    def test_no_plan_progress_without_steps(self):
        executor = SingleAgentExecutor(agent_class=MagicMock(), llm=MagicMock())

        with patch(
            "internal.service.executors.single_agent_executor.AgentTaskExecutor"
        ), patch(
            "internal.service.executors.single_agent_executor.ExecutionCoordinatorService"
        ) as coordinator_class:
            coordinator_class.return_value.execute.return_value = []
            events = list(executor.execute(
                query="你好",
                conversation=_conv(),
                message=_msg(),
                execution_mode="direct_answer",
                routing_decision={"execution_mode": "direct_answer"},
            ))

        assert not [e for e in events if e.startswith("event: agent_progress")]


class TestProgressSsePassThrough:
    def test_progress_thought_is_forwarded_even_without_text(self):
        thought = build_tool_progress_thought(
            task_id=uuid4(),
            event_id=uuid4(),
            tool_name="web_search",
            status=ProgressStatus.RUNNING,
        )
        sse = SingleAgentExecutor._thought_to_realtime_sse(
            thought, "conv-1", "msg-1"
        )

        assert sse is not None
        assert sse.startswith(f"event: {QueueEvent.AGENT_PROGRESS.value}")
        payload = _parse_payload(sse)
        assert payload["tool_input"]["progress"]["stage"] == "tool"
        assert payload["message_id"] == "msg-1"

    def test_empty_technical_events_are_still_skipped(self):
        thought = AgentThought(
            id=uuid4(),
            task_id=uuid4(),
            event=QueueEvent.AGENT_THOUGHT,
        )
        assert SingleAgentExecutor._thought_to_realtime_sse(
            thought, "conv-1", "msg-1"
        ) is None


class TestDirectAnswerToolProgress:
    def _executor(self, tool):
        return DirectAnswerExecutor(tools=[tool])

    def test_emits_running_then_success(self):
        class _Tool:
            name = "search_knowledge_base"

            def invoke(self, args):
                return "检索结果"

        executor = self._executor(_Tool())
        events = list(executor._execute_tool_calls(
            [{"id": "call-1", "name": "search_knowledge_base", "arguments": "{}"}],
            message_id=str(uuid4()),
            conversation_id="conv-1",
        ))

        progress = [
            _parse_payload(e)["tool_input"]["progress"] for e in events
            if e.startswith("event: agent_progress")
        ]
        assert [p["status"] for p in progress] == ["running", "success"]
        assert len({p["event_id"] for p in progress}) == 1
        assert progress[0]["tool_label"] == "知识库检索"
        # 技术事件（原始结果）仍在，供管理端/审计面
        assert any(e.startswith("event: dataset_retrieval") for e in events)
        # 落库集合包含进度（direct_answer 的 collected_thoughts 为 dict 载荷）
        assert any(
            item.get("event") == QueueEvent.AGENT_PROGRESS.value
            for item in executor.collected_thoughts
        )

    def test_emits_error_when_tool_raises(self):
        class _Tool:
            name = "web_search"

            def invoke(self, args):
                raise RuntimeError("boom")

        executor = self._executor(_Tool())
        events = list(executor._execute_tool_calls(
            [{"id": "call-1", "name": "web_search", "arguments": "{}"}],
            message_id=str(uuid4()),
            conversation_id="conv-1",
        ))

        progress = [
            _parse_payload(e)["tool_input"]["progress"] for e in events
            if e.startswith("event: agent_progress")
        ]
        assert [p["status"] for p in progress] == ["running", "error"]
        assert progress[1]["reason"] == "error"

    def test_emits_error_when_tool_missing(self):
        executor = DirectAnswerExecutor(tools=[])
        events = list(executor._execute_tool_calls(
            [{"id": "call-1", "name": "not_exists", "arguments": "{}"}],
            message_id=str(uuid4()),
            conversation_id="conv-1",
        ))

        progress = [
            _parse_payload(e)["tool_input"]["progress"] for e in events
            if e.startswith("event: agent_progress")
        ]
        assert [p["status"] for p in progress] == ["running", "error"]
        # 英文工具名不得进入用户面文案
        assert progress[1]["tool_label"] == "工具"
