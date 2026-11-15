"""工具结果 hard_stop：在 Agent 循环层强制收口。

历史故障（2026-10-31）：桌面端离线时 browser_action 返回
``hard_stop=True`` 与「不要用终端/沙箱替代」的文案，但 Agent 循环只把它当
普通工具结果，模型下一轮继续调 execute_code，用户看到任务「报告卡点后仍
在跑工具」。修复后：当前批剩余工具不再执行、本轮直接结束并给出可读结论。
"""

from types import SimpleNamespace
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.constants import END

from internal.core.agent.agents.function_call_agent import FunctionCallAgent
from internal.core.agent.entities.agent_entity import AgentConfig
from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.entities.tool_policy_entity import ToolPolicy
from internal.core.agent.execution_target_context import current_execution_target
from internal.entity.conversation_entity import InvokeFrom
from internal.entity.execution_target_entity import ExecutionTarget


class _FakeQueueManager:
    def __init__(self):
        self.published = []

    def publish(self, task_id, thought):
        self.published.append((task_id, thought))


class _HardStopTool:
    name = "desktop_probe"

    def __init__(self):
        self.invocations = []

    def invoke(self, args):
        self.invocations.append(args)
        return {
            "ok": False,
            "error_code": "desktop_offline",
            "hard_stop": True,
            "error": (
                "未找到可用的桌面端连接（当前账号未注册在线设备）\n"
                "【停止】不要用终端、沙箱或静态抓取替代，请告知用户启动桌面端。"
            ),
        }


class _ShouldNotRunTool:
    # 用不会触发确认链路的工具名：本用例只验证「同批剩余工具不执行」，
    # 用 execute_code 会先走确认创建（依赖真实 account 外键）而干扰断言。
    name = "desktop_probe_pending"

    def __init__(self):
        self.invocations = []

    def invoke(self, args):
        self.invocations.append(args)
        raise AssertionError("hard_stop 后不得继续执行同批工具")


def _build_config(tools, execution_target=None):
    return AgentConfig.model_construct(
        user_id=uuid4(),
        invoke_from=InvokeFrom.ASSISTANT_AGENT,
        max_iteration_count=60,
        preset_prompt="preset",
        enable_long_term_memory=False,
        tools=tools,
        tool_policy=ToolPolicy(),
        execution_target=execution_target,
        review_config={
            "enable": False,
            "keywords": [],
            "inputs_config": {"enable": False, "preset_response": ""},
            "outputs_config": {"enable": False},
        },
    )


def _build_agent(monkeypatch, tools, execution_target=None):
    agent = FunctionCallAgent.model_construct(
        llm=SimpleNamespace(),
        agent_config=_build_config(tools=tools, execution_target=execution_target),
    )
    agent._agent_queue_manager = _FakeQueueManager()
    monkeypatch.setattr(agent, "_publish_tool_progress", lambda *a, **kw: None)
    monkeypatch.setattr(agent, "_build_tool_output_emitter", lambda *a, **kw: None)
    monkeypatch.setattr(agent, "_build_tool_background_registrar", lambda *a, **kw: None)
    monkeypatch.setattr(agent, "_lookup_registered_tool_result", lambda *a, **kw: None)
    monkeypatch.setattr(agent, "_is_crash_interrupted_tool", lambda *a, **kw: False)
    monkeypatch.setattr(agent, "_observe_tool_output_injection", lambda *a, **kw: None)
    monkeypatch.setattr(
        FunctionCallAgent,
        "_apply_tool_result_policy",
        staticmethod(lambda messages, _config: messages),
    )
    return agent


def test_hard_stop_ends_turn_and_skips_remaining_tools(monkeypatch):
    tool = _HardStopTool()
    pending_tool = _ShouldNotRunTool()
    agent = _build_agent(monkeypatch, [tool, pending_tool])
    state = {
        "task_id": uuid4(),
        "messages": [
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "call-1", "name": "desktop_probe", "args": {}},
                    {"id": "call-2", "name": "desktop_probe_pending", "args": {}},
                ],
            )
        ],
    }

    result = agent._tools_node(state)

    # 1.本轮标记置位 → 条件边结束图，不再回 LLM 继续绕路
    assert result["hard_stop"] is True
    assert FunctionCallAgent._tools_after_condition(result) == END
    # 2.当前工具执行一次，同批后续工具不执行但必须闭合
    assert tool.invocations == [{}]
    assert pending_tool.invocations == []
    tool_messages = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in tool_messages] == ["call-1", "call-2"]
    assert "依赖能力不可用" in str(tool_messages[1].content)
    # 3.用户可见结论 + AGENT_END 都已发出（正文不会因没有 LLM 轮次而丢失）
    events = [thought for _, thought in agent._agent_queue_manager.published]
    answer_events = [
        thought
        for thought in events
        if str(getattr(thought.event, "value", thought.event)) == QueueEvent.AGENT_MESSAGE.value
        and "这一轮我先停在这里" in str(thought.answer)
    ]
    assert answer_events
    assert any(
        str(getattr(thought.event, "value", thought.event)) == QueueEvent.AGENT_END.value
        for thought in events
    )


def test_extract_hard_stop_answer_ignores_normal_tool_results():
    assert FunctionCallAgent._extract_hard_stop_answer({"ok": True}) == ""
    assert FunctionCallAgent._extract_hard_stop_answer("not-json") == ""
    assert FunctionCallAgent._extract_hard_stop_answer({"ok": False}) == ""


def test_extract_hard_stop_answer_parses_serialized_tool_result():
    answer = FunctionCallAgent._extract_hard_stop_answer(
        '{"ok": false, "hard_stop": true, "error": "桌面端离线\\n【停止】不要替代"}'
    )

    assert "桌面端离线" in answer
    assert "这一轮我先停在这里" in answer
    # 工具卡已完整展示错误原因，最终回答不重复【停止】后的长指令
    assert "【停止】" not in answer


class _ExecutionTargetProbeTool:
    name = "execution_target_probe"

    def __init__(self):
        self.seen = []

    def invoke(self, args):
        target = current_execution_target()
        self.seen.append(target)
        return {"ok": True, "scope": getattr(target, "scope", "")}


def test_tool_invocation_receives_agent_execution_target(monkeypatch):
    tool = _ExecutionTargetProbeTool()
    agent = _build_agent(
        monkeypatch,
        [tool],
        execution_target=ExecutionTarget.device("device-1"),
    )
    state = {
        "task_id": uuid4(),
        "messages": [
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "call-1", "name": "execution_target_probe", "args": {}}
                ],
            )
        ],
    }

    agent._tools_node(state)

    assert len(tool.seen) == 1
    assert tool.seen[0].is_device is True
    assert tool.seen[0].device_id == "device-1"
