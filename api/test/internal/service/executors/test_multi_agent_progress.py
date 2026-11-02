"""多智能体路径的用户面进度：派发卡片 + 卡片内实时明细。

覆盖：dispatch roster、智能体卡片生命周期（running → success/error）、子代理进度
归属打标、子代理技术事件不外发但仍落库。
"""

import json
from unittest.mock import MagicMock, patch
from uuid import uuid4

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.service.executors.multi_agent_executor import (
    MultiAgentExecutor,
    _SubtaskTaskExecutor,
)


def _parse_payload(sse_event):
    return json.loads(sse_event.split("data:", 1)[1].strip())


def _progress_payload(sse_event):
    return _parse_payload(sse_event)["tool_input"]["progress"]


def _conv():
    from types import SimpleNamespace

    return SimpleNamespace(id=uuid4())


def _msg():
    from types import SimpleNamespace

    return SimpleNamespace(id=uuid4())


def _routing_decision():
    return {
        "execution_mode": "multi_agent_parallel",
        "reason": "多领域任务",
        "task_plan_summary": {
            "aggregation_strategy": "concat",
            "agents": [
                {
                    "task_id": "t1",
                    "title": "任务一",
                    "description": "分析数据",
                    "agent_pool": "data",
                    "depends_on": [],
                    "execution_order": 0,
                },
                {
                    "task_id": "t2",
                    "title": "任务二",
                    "description": "撰写报告",
                    "agent_pool": "writing",
                    "depends_on": ["t1"],
                    "execution_order": 1,
                },
            ],
        },
    }


class _ListQueue:
    def __init__(self):
        self.items = []

    def put(self, value):
        self.items.append(value)

    def progress_payloads(self):
        return [
            _progress_payload(item)
            for item in self.items
            if isinstance(item, str) and item.startswith("event: agent_progress")
        ]


def _host():
    return MultiAgentExecutor(
        agent_class=object,
        agent_config={},
        tools=[],
        llm="host-llm",
        query="q",
        collected_thoughts=[],
    )


def _fake_task_executor(mock_class, answers):
    fake = MagicMock()

    def _execute(item, context=None):
        return {
            "agent_id": item.task_id,
            "task_id": item.task_id,
            "answer": answers.get(item.task_id, ""),
            "confidence": 1.0,
            "sources": [],
            "tool_calls": [],
            "warnings": [],
            "errors": [],
            "cost": {},
            "metadata": {"token_usage": {}, "latency": 0.1},
        }

    fake.execute.side_effect = _execute
    mock_class.return_value = fake
    return fake


class TestMultiAgentUserProgress:
    def test_dispatch_roster_emitted_after_task_plan(self):
        executor = MultiAgentExecutor(agent_class=MagicMock(), llm=MagicMock())

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            _fake_task_executor(mock_class, {"t1": "A", "t2": "B"})
            events = list(executor.execute(
                query="任务",
                conversation=_conv(),
                message=_msg(),
                execution_mode="multi_agent_parallel",
                routing_decision=_routing_decision(),
            ))

        assert events[0].startswith("event: subtask_started")
        progress_payloads = [
            _progress_payload(e) for e in events
            if e.startswith("event: agent_progress")
        ]
        dispatch = [p for p in progress_payloads if p["stage"] == "dispatch"]
        assert len(dispatch) == 1
        assert dispatch[0]["status"] == "success"
        assert dispatch[0]["agents"] == [
            {"id": "t1", "name": "任务一", "order": 0},
            {"id": "t2", "name": "任务二", "order": 1},
        ]
        # 每个智能体也有自己的卡片生命周期（running → success）
        agent_payloads = [p for p in progress_payloads if p["stage"] == "agent"]
        assert [(p["agent_id"], p["status"]) for p in agent_payloads] == [
            ("t1", "running"),
            ("t1", "success"),
            ("t2", "running"),
            ("t2", "success"),
        ]
        # 派发清单需落库（刷新后卡片列表仍在）
        assert any(
            thought.event == QueueEvent.AGENT_PROGRESS
            for thought in executor.collected_thoughts
        )

    def test_agent_cards_and_child_details_are_streamed(self):
        from internal.entity.execution_orchestration_entity import TaskPlanItem

        host = _host()
        sse_queue = _ListQueue()
        task_executor = _SubtaskTaskExecutor(
            host=host,
            sse_queue=sse_queue,
            conversation_id="c1",
            message_id=str(uuid4()),
        )
        item = TaskPlanItem(task_id="t1", title="资料检索", description="查资料")

        child_progress = AgentThought(
            id=uuid4(),
            task_id=uuid4(),
            event=QueueEvent.AGENT_PROGRESS,
            tool="web_search",
            tool_input={
                "progress": {
                    "stage": "tool",
                    "status": "running",
                    "event_id": "child-1",
                    "tool_label": "统一网页搜索",
                }
            },
        )
        child_technical = AgentThought(
            id=uuid4(),
            task_id=uuid4(),
            event=QueueEvent.AGENT_MESSAGE,
            answer="子代理草稿",
        )

        def _emitter_side_effect(_item, context=None):
            emitter = mock_class.call_args.kwargs["event_emitter"]
            emitter(child_progress)
            emitter(child_technical)
            return {
                "agent_id": "t1",
                "task_id": "t1",
                "answer": "查到了 3 篇资料",
                "errors": [],
                "warnings": [],
                "sources": [],
                "confidence": 1.0,
            }

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            mock_class.return_value.execute.side_effect = _emitter_side_effect
            task_executor.execute(item)

        payloads = sse_queue.progress_payloads()
        # 卡片生命周期：running → success（同一 event_id，前端原地更新）
        agent_payloads = [p for p in payloads if p["stage"] == "agent"]
        assert [p["status"] for p in agent_payloads] == ["running", "success"]
        assert len({p["event_id"] for p in agent_payloads}) == 1
        assert agent_payloads[1]["agent_id"] == "t1"
        assert agent_payloads[1]["agent_name"] == "资料检索"
        assert agent_payloads[1]["text"] == "查到了 3 篇资料"
        # 子代理进度带归属，前端放进对应卡片
        child = [p for p in payloads if p.get("agent_id") == "t1" and p["stage"] == "tool"]
        assert child and child[0]["tool_label"] == "统一网页搜索"
        # 子代理正文不进入主流（避免污染主答案气泡）
        assert not any(
            isinstance(item_, str)
            and item_.startswith("event: agent_message")
            and "子代理草稿" in item_
            for item_ in sse_queue.items
        )
        # 但技术事件仍全量落库（管理端/调试面）
        collected_events = [thought.event for thought in host.collected_thoughts]
        assert QueueEvent.AGENT_MESSAGE in collected_events
        assert QueueEvent.AGENT_PROGRESS in collected_events

    def test_confirmation_required_from_subtask_is_forwarded(self):
        """子代理内的审批事件必须外发：否则沙箱等高风险工具的审批卡片不弹。

        历史缺陷：多智能体路径只放行 agent_progress，子代理的
        tool_confirmation_required 被静默丢弃 → 用户只看到「确认机制不可用，已阻止执行」。
        """
        from internal.entity.execution_orchestration_entity import TaskPlanItem

        host = _host()
        sse_queue = _ListQueue()
        task_executor = _SubtaskTaskExecutor(
            host=host,
            sse_queue=sse_queue,
            conversation_id="c1",
            message_id=str(uuid4()),
        )
        item = TaskPlanItem(task_id="t1", title="代码计算", description="算 1..100 的和")

        confirmation_thought = AgentThought(
            id=uuid4(),
            task_id=uuid4(),
            event=QueueEvent.TOOL_CONFIRMATION_REQUIRED,
            thought="高风险工具 execute_code 需要用户授权后才能执行。",
            observation="确认ID: 11111111-2222-3333-4444-555555555555。",
            tool="execute_code",
            tool_input={"code": "print(sum(range(1, 101)))"},
            confirmation_id="11111111-2222-3333-4444-555555555555",
            confirmation_status="pending",
        )

        def _emitter_side_effect(_item, context=None):
            emitter = mock_class.call_args.kwargs["event_emitter"]
            emitter(confirmation_thought)
            return {
                "agent_id": "t1",
                "task_id": "t1",
                "answer": "5050",
                "errors": [],
                "warnings": [],
                "sources": [],
                "confidence": 1.0,
            }

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            mock_class.return_value.execute.side_effect = _emitter_side_effect
            task_executor.execute(item)

        forwarded = [
            item_
            for item_ in sse_queue.items
            if isinstance(item_, str)
            and item_.startswith(f"event: {QueueEvent.TOOL_CONFIRMATION_REQUIRED.value}")
        ]
        assert len(forwarded) == 1
        payload = _parse_payload(forwarded[0])
        assert payload["confirmation_id"] == "11111111-2222-3333-4444-555555555555"
        assert payload["tool"] == "execute_code"

    def test_failed_subtask_emits_error_card(self):
        from internal.entity.execution_orchestration_entity import TaskPlanItem

        sse_queue = _ListQueue()
        task_executor = _SubtaskTaskExecutor(
            host=_host(),
            sse_queue=sse_queue,
            conversation_id="c1",
            message_id=str(uuid4()),
        )
        item = TaskPlanItem(task_id="t1", title="资料检索", description="查资料")

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            mock_class.return_value.execute.return_value = {
                "agent_id": "t1",
                "task_id": "t1",
                "answer": "",
                "errors": ["tool_invocation_timeout"],
                "warnings": [],
                "sources": [],
                "confidence": 0,
            }
            task_executor.execute(item)

        agent_payloads = [
            p for p in sse_queue.progress_payloads() if p["stage"] == "agent"
        ]
        assert [p["status"] for p in agent_payloads] == ["running", "error"]

    def test_executor_exception_emits_error_card(self):
        from internal.entity.execution_orchestration_entity import TaskPlanItem

        sse_queue = _ListQueue()
        task_executor = _SubtaskTaskExecutor(
            host=_host(),
            sse_queue=sse_queue,
            conversation_id="c1",
            message_id=str(uuid4()),
        )
        item = TaskPlanItem(task_id="t1", title="资料检索", description="查资料")

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            mock_class.return_value.execute.side_effect = RuntimeError("boom")
            task_executor.execute(item)

        agent_payloads = [
            p for p in sse_queue.progress_payloads() if p["stage"] == "agent"
        ]
        assert [p["status"] for p in agent_payloads] == ["running", "error"]

    def test_skipped_dependency_subtask_gets_terminal_card(self):
        """依赖失败被跳过的子任务不会经过 execute，也必须补终态（历史：永远「等待中」）。"""
        from internal.entity.execution_orchestration_entity import TaskPlanItem

        executor = MultiAgentExecutor(agent_class=MagicMock(), llm=MagicMock())

        def _execute(item, context=None):
            if item.task_id == "t1":
                raise RuntimeError("上游失败")
            return {
                "agent_id": item.task_id,
                "task_id": item.task_id,
                "answer": "不该执行",
                "errors": [],
                "warnings": [],
                "sources": [],
                "confidence": 0,
            }

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            mock_class.return_value.execute.side_effect = _execute
            events = list(executor.execute(
                query="任务",
                conversation=_conv(),
                message=_msg(),
                execution_mode="multi_agent_sequential",
                routing_decision=_routing_decision(),
            ))

        progress_payloads = [
            _progress_payload(e) for e in events
            if e.startswith("event: agent_progress")
        ]
        agent_payloads = [p for p in progress_payloads if p["stage"] == "agent"]
        t2_statuses = [p["status"] for p in agent_payloads if p["agent_id"] == "t2"]
        # 依赖失败的 t2 从未执行，但卡片不能停在 pending
        assert t2_statuses == ["error"]
        assert all(p["status"] != "pending" for p in agent_payloads)

    def test_finalize_missing_cards_marks_cancelled(self):
        from internal.core.agent.user_progress import ProgressStatus
        from internal.entity.execution_orchestration_entity import TaskPlanItem

        sse_queue = _ListQueue()
        task_executor = _SubtaskTaskExecutor(
            host=_host(),
            sse_queue=sse_queue,
            conversation_id="c1",
            message_id=str(uuid4()),
        )
        item = TaskPlanItem(task_id="t1", title="资料检索", description="查资料")

        task_executor.finalize_missing_cards([item], [], cancelled=True)

        agent_payloads = [
            p for p in sse_queue.progress_payloads() if p["stage"] == "agent"
        ]
        assert [(p["agent_id"], p["status"]) for p in agent_payloads] == [
            ("t1", "cancelled")
        ]

        # 已收到终态的卡片不会被收尾覆盖
        task_executor._emit_agent_progress(item, status=ProgressStatus.SUCCESS)
        task_executor.finalize_missing_cards([item], [], cancelled=True)
        statuses = [
            p["status"] for p in sse_queue.progress_payloads() if p["stage"] == "agent"
        ]
        assert statuses == ["cancelled", "success"]

