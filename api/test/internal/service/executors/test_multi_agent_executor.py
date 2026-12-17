import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from internal.entity.cancel_token_entity import CancelToken
from internal.service.executors.multi_agent_executor import MultiAgentExecutor
from internal.service.subtask_registry_service import SubtaskRegistryService


def _parse_payload(sse_event):
    return json.loads(sse_event.split("data:", 1)[1].strip())


def _conv():
    return SimpleNamespace(id=uuid4())


def _msg():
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
                    "timeout_seconds": 30,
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


def _fake_task_executor(mock_class, answers):
    fake = MagicMock()

    def _execute(item, context=None):
        answer = answers.get(item.task_id, "")
        return {
            "agent_id": item.task_id,
            "task_id": item.task_id,
            "answer": answer,
            "confidence": 1.0,
            "sources": [],
            "tool_calls": [],
            "warnings": [],
            "errors": [],
            "cost": {},
            "metadata": {
                "token_usage": {"total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0},
                "latency": 0.1,
            },
        }

    fake.execute.side_effect = _execute
    mock_class.return_value = fake
    return fake


class TestMultiAgentExecutor:
    def test_summarize_uses_llm_synthesis(self):
        captured = {}

        class _FakeLLM:
            def invoke(self, messages):
                captured["messages"] = messages
                return SimpleNamespace(content="综合结论：已完成分析与报告")

        executor = MultiAgentExecutor(
            agent_class=MagicMock(),
            llm=_FakeLLM(),
        )
        decision = _routing_decision()
        decision["task_plan_summary"]["aggregation_strategy"] = "summarize"

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            _fake_task_executor(mock_class, {"t1": "数据分析完成", "t2": "报告撰写完成"})
            events = list(executor.execute(
                query="任务",
                conversation=_conv(),
                message=_msg(),
                execution_mode="multi_agent_parallel",
                routing_decision=decision,
            ))

        final_messages = [
            _parse_payload(e) for e in events
            if e.startswith("event: agent_message")
        ]
        assert final_messages[0]["answer"] == "综合结论：已完成分析与报告"
        assert len(captured["messages"]) == 2

    def test_summarize_falls_back_to_concat(self):
        class _BrokenLLM:
            def invoke(self, messages):
                raise RuntimeError("llm down")

        executor = MultiAgentExecutor(
            agent_class=MagicMock(),
            llm=_BrokenLLM(),
        )
        decision = _routing_decision()
        decision["task_plan_summary"]["aggregation_strategy"] = "summarize"

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            _fake_task_executor(mock_class, {"t1": "数据分析完成", "t2": "报告撰写完成"})
            events = list(executor.execute(
                query="任务",
                conversation=_conv(),
                message=_msg(),
                execution_mode="multi_agent_parallel",
                routing_decision=decision,
            ))

        final_messages = [
            _parse_payload(e) for e in events
            if e.startswith("event: agent_message")
        ]
        assert "数据分析完成" in final_messages[0]["answer"]
        assert "报告撰写完成" in final_messages[0]["answer"]

    def test_registers_cancel_token(self):
        registry = MagicMock()
        cancel_token = CancelToken()
        executor = MultiAgentExecutor(
            agent_class=MagicMock(),
            llm=MagicMock(),
            subtask_registry=registry,
            cancel_token=cancel_token,
        )
        message = _msg()

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            fake = MagicMock()
            fake.execute.return_value = {
                "agent_id": "t1",
                "task_id": "t1",
                "answer": "完成",
                "errors": [],
                "metadata": {},
            }
            mock_class.return_value = fake
            list(executor.execute(
                query="任务",
                conversation=_conv(),
                message=message,
                execution_mode="multi_agent_parallel",
                routing_decision=_routing_decision(),
            ))

        registry.register_cancel_token.assert_called_once_with(str(message.id), cancel_token)

    def test_emits_subtask_events_and_registers_snapshot(self):
        registry = SubtaskRegistryService()
        executor = MultiAgentExecutor(
            agent_class=MagicMock(),
            llm=MagicMock(),
            subtask_registry=registry,
        )
        message = _msg()

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            _fake_task_executor(mock_class, {"t1": "数据分析完成", "t2": "报告撰写完成"})
            events = list(executor.execute(
                query="完成分析和报告",
                conversation=_conv(),
                message=message,
                execution_mode="multi_agent_parallel",
                routing_decision=_routing_decision(),
            ))

        assert events[0].startswith("event: subtask_started")
        plan = _parse_payload(events[0])
        assert plan["task_count"] == 2
        assert [item["task_id"] for item in plan["items"]] == ["t1", "t2"]
        assert plan["items"][0]["timeout_seconds"] == 30

        running = [
            _parse_payload(e) for e in events
            if e.startswith("event: subtask_running")
        ]
        assert [item["task_id"] for item in running] == ["t1", "t2"]
        assert all(item["status"] == "running" for item in running)

        completed = [
            _parse_payload(e) for e in events
            if e.startswith("event: subtask_completed")
        ]
        assert [item["task_id"] for item in completed] == ["t1", "t2"]
        assert all(item["status"] == "completed" for item in completed)

        final_messages = [
            _parse_payload(e) for e in events
            if e.startswith("event: agent_message")
        ]
        assert len(final_messages) == 1
        assert "数据分析完成" in final_messages[0]["answer"]
        assert "报告撰写完成" in final_messages[0]["answer"]

        assert events[-1].startswith("event: agent_end")
        snapshot = registry.snapshot(str(message.id))
        assert snapshot is not None
        assert snapshot["task_count"] == 2
        assert all(item["status"] == "completed" for item in snapshot["items"])
        assert all(item["last_activity_at"] > 0 for item in snapshot["items"])

    def test_failed_subtask_is_reported_and_skipped_in_answer(self):
        registry = SubtaskRegistryService()
        executor = MultiAgentExecutor(
            agent_class=MagicMock(),
            llm=MagicMock(),
            subtask_registry=registry,
        )
        message = _msg()

        def _failing_execute(item, context=None):
            if item.task_id == "t2":
                return {
                    "agent_id": item.task_id,
                    "task_id": item.task_id,
                    "answer": "",
                    "errors": ["agent_execution_failed"],
                    "confidence": 0,
                }
            return {
                "agent_id": item.task_id,
                "task_id": item.task_id,
                "answer": "任务一完成",
                "confidence": 1.0,
                "errors": [],
                "metadata": {},
            }

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            fake = MagicMock()
            fake.execute.side_effect = _failing_execute
            mock_class.return_value = fake
            events = list(executor.execute(
                query="任务",
                conversation=_conv(),
                message=message,
                execution_mode="multi_agent_parallel",
                routing_decision=_routing_decision(),
            ))

        completed = [
            _parse_payload(e) for e in events
            if e.startswith("event: subtask_completed")
        ]
        by_id = {item["task_id"]: item for item in completed}
        assert by_id["t2"]["status"] == "failed"
        assert by_id["t2"]["errors"] == ["agent_execution_failed"]

        final_messages = [
            _parse_payload(e) for e in events
            if e.startswith("event: agent_message")
        ]
        assert "任务一完成" in final_messages[0]["answer"]
        assert "任务二" not in final_messages[0]["answer"]

        snapshot = registry.snapshot(str(message.id))
        status_by_id = {item["task_id"]: item["status"] for item in snapshot["items"]}
        assert status_by_id == {"t1": "completed", "t2": "failed"}

    def test_subtask_executor_resolves_model_by_tier(self, monkeypatch):
        from internal.entity.execution_orchestration_entity import TaskPlanItem
        from internal.service.executors.multi_agent_executor import _SubtaskTaskExecutor

        resolved = []
        monkeypatch.setattr(
            "internal.service.language_model_service.LanguageModelService.get_chat_model_by_tier",
            lambda tier: resolved.append(tier) or ("llm-" + str(tier)),
        )

        host = SimpleNamespace(
            agent_class=object,
            agent_config={},
            tools=[],
            history=[],
            llm="host-llm",
            long_term_memory=None,
            user_memory=None,
            user_goals=None,
            subtask_registry=None,
            query="q",
        )
        executor = _SubtaskTaskExecutor(
            host=host,
            sse_queue=object(),
            conversation_id="c1",
            message_id="m1",
        )

        item = TaskPlanItem(task_id="t1", title="t", model_tier="3")
        assert executor._resolve_llm_for_item(item) == "llm-3"
        assert resolved == ["3"]

        # 2026-10-19 行为变更：tier 有值就**真的去取该档位模型**，不再把 "1" 当
        # 「用宿主主模型」。宿主主模型是 admin 配的（可能是强模型），指挥官标了轻量档
        # 却用强模型跑，既不省钱也不是指挥官的本意。
        default_item = TaskPlanItem(task_id="t2", title="t", model_tier="1")
        assert executor._resolve_llm_for_item(default_item) == "llm-1"

        # tier 为空才是「没有模型意图」→ 复用宿主主模型
        no_tier_item = TaskPlanItem(task_id="t3", title="t", model_tier="")
        assert executor._resolve_llm_for_item(no_tier_item) == "host-llm"

        assert resolved == ["3", "1"]

    def test_resolve_llm_falls_back_to_host_on_tier_error(self, monkeypatch):
        from internal.entity.execution_orchestration_entity import TaskPlanItem
        from internal.service.executors.multi_agent_executor import _SubtaskTaskExecutor

        def _boom(tier):
            raise RuntimeError("no model in pool")

        monkeypatch.setattr(
            "internal.service.language_model_service.LanguageModelService.get_chat_model_by_tier",
            classmethod(lambda cls, tier: _boom(tier)),
        )

        host = SimpleNamespace(
            agent_class=object,
            agent_config={},
            tools=[],
            history=[],
            llm="host-llm",
            long_term_memory=None,
            user_memory=None,
            user_goals=None,
            subtask_registry=None,
            query="q",
        )
        executor = _SubtaskTaskExecutor(
            host=host,
            sse_queue=object(),
            conversation_id="c1",
            message_id="m1",
        )

        item = TaskPlanItem(task_id="t1", title="t", model_tier="3")
        assert executor._resolve_llm_for_item(item) == "host-llm"

    @staticmethod
    def _subtask_host(tools, resolver):
        return SimpleNamespace(
            agent_class=object,
            agent_config={},
            tools=tools,
            history=[],
            llm="host-llm",
            long_term_memory=None,
            user_memory=None,
            user_goals=None,
            turn_context_sections=[
                {
                    "kind": "work_items",
                    "tag": "未完成事项",
                    "text": "待办A",
                    "source": "work_item_service",
                }
            ],
            subtask_registry=None,
            query="q",
            subtask_tool_resolver=resolver,
        )

    def test_subtask_tools_resolved_per_item_and_exposed_in_sse(self):
        """子任务按自身描述自检索工具，并写回 item.tools 供 SSE 展示。"""
        from internal.entity.execution_orchestration_entity import TaskPlanItem
        from internal.service.executors.multi_agent_executor import _SubtaskTaskExecutor

        class _FakeTool:
            def __init__(self, name):
                self.name = name

        class _ListQueue:
            def __init__(self):
                self.items = []

            def put(self, value):
                self.items.append(value)

        resolved_queries = []

        def _resolver(item):
            resolved_queries.append(item.description)
            return [_FakeTool("resolved_tool")]

        sse_queue = _ListQueue()
        executor = _SubtaskTaskExecutor(
            host=self._subtask_host([_FakeTool("host_tool")], _resolver),
            sse_queue=sse_queue,
            conversation_id="c1",
            message_id="m1",
        )
        item = TaskPlanItem(task_id="t1", title="t", description="分析数据")

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            mock_class.return_value.execute.return_value = {
                "agent_id": "t1",
                "task_id": "t1",
                "answer": "ok",
                "errors": [],
                "warnings": [],
                "sources": [],
                "confidence": 1.0,
            }
            executor.execute(item)

        assert resolved_queries == ["分析数据"]
        assert [t.name for t in mock_class.call_args.kwargs["tools"]] == ["resolved_tool"]
        assert mock_class.call_args.kwargs["turn_context_sections"][0]["kind"] == "work_items"
        assert item.tools == ["resolved_tool"]
        running = _parse_payload(sse_queue.items[0])
        assert running["tools"] == ["resolved_tool"]

    def test_subtask_tools_fall_back_to_host_when_resolver_fails(self):
        """解析器抛错时回退主 Agent 基线工具集，子任务不会失去工具。"""
        from internal.entity.execution_orchestration_entity import TaskPlanItem
        from internal.service.executors.multi_agent_executor import _SubtaskTaskExecutor

        class _FakeTool:
            def __init__(self, name):
                self.name = name

        class _ListQueue:
            def __init__(self):
                self.items = []

            def put(self, value):
                self.items.append(value)

        def _broken_resolver(item):
            raise RuntimeError("boom")

        executor = _SubtaskTaskExecutor(
            host=self._subtask_host([_FakeTool("host_tool")], _broken_resolver),
            sse_queue=_ListQueue(),
            conversation_id="c1",
            message_id="m1",
        )
        item = TaskPlanItem(task_id="t1", title="t", description="分析数据")

        with patch(
            "internal.service.executors.multi_agent_executor.AgentTaskExecutor"
        ) as mock_class:
            mock_class.return_value.execute.return_value = {
                "agent_id": "t1",
                "task_id": "t1",
                "answer": "ok",
                "errors": [],
                "warnings": [],
                "sources": [],
                "confidence": 1.0,
            }
            executor.execute(item)

        assert [t.name for t in mock_class.call_args.kwargs["tools"]] == ["host_tool"]


def test_subtask_identity_binding_should_beat_model_hint(monkeypatch):
    """Agent 显式绑定优先于指挥官的模型提示：同一 Agent 稳定走同一模型。"""
    from internal.entity.execution_orchestration_entity import TaskPlanItem
    from internal.service.executors.multi_agent_executor import _SubtaskTaskExecutor

    calls = []
    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_chat_model_by_model_id",
        classmethod(lambda cls, model_id: (calls.append(model_id) or f"llm-{model_id}", "")),
    )
    host = SimpleNamespace(
        agent_class=object,
        agent_config={},
        tools=[],
        history=[],
        llm="host-llm",
        long_term_memory=None,
        user_memory=None,
        subtask_registry=None,
        query="q",
    )
    executor = _SubtaskTaskExecutor(
        host=host, sse_queue=object(), conversation_id="c1", message_id="m1"
    )
    identity = SimpleNamespace(model_id="bound-model", display_name="Agent")
    item = TaskPlanItem(task_id="t1", title="t", model_id_hint="hint-model")

    assert executor._resolve_llm_for_item(item, identity) == "llm-bound-model"
    # hint 不再参与解析
    assert calls == ["bound-model"]


def test_subtask_capabilities_should_beat_identity_binding(monkeypatch):
    """硬能力要求（视觉/长上下文）优先于稳定绑定，避免用不支持能力的模型。"""
    from internal.entity.execution_orchestration_entity import TaskPlanItem
    from internal.service.executors.multi_agent_executor import _SubtaskTaskExecutor

    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_chat_model_by_capabilities",
        classmethod(
            lambda cls, caps: ("llm-vision", SimpleNamespace(model_name="vision"), "")
        ),
    )
    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_chat_model_by_model_id",
        classmethod(lambda cls, model_id: ("llm-bound", "")),
    )
    host = SimpleNamespace(
        agent_class=object,
        agent_config={},
        tools=[],
        history=[],
        llm="host-llm",
        long_term_memory=None,
        user_memory=None,
        subtask_registry=None,
        query="q",
    )
    executor = _SubtaskTaskExecutor(
        host=host, sse_queue=object(), conversation_id="c1", message_id="m1"
    )
    identity = SimpleNamespace(model_id="bound-model", display_name="Agent")
    item = TaskPlanItem(
        task_id="t1", title="t", required_model_capabilities=["vision"]
    )

    assert executor._resolve_llm_for_item(item, identity) == "llm-vision"
