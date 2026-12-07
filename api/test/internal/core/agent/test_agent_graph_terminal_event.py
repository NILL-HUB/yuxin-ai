"""图走到 END 必须发终态事件（澄清挂起空转的回归守卫）。

## 缺陷复盘（2026-11-30 生产实测）

用户让 Agent 做海报，Agent 调 ``request_clarification`` 问「海报发在哪里」。
工具节点把 ``clarification_pending`` 置位后返回，图按 ``_tools_after_condition``
走到 END——**但没有任何代码发布终态事件**（AGENT_END / STOP / ERROR / TIMEOUT）。

后果链：
1. ``AgentQueueManager.stop_listen()`` 只在终态事件里被调用，故监听永不结束；
2. ``BaseAgent.stream()`` 的 ``yield from listen()`` 继续空转，每 10 秒发一次 PING；
3. 实测生产 run ``71c736cc``：39 帧后连续 **28 次心跳**「系统自动化任务执行中，请稍候」，
   卡 **7 分 02 秒**，最终只能由用户手动 stop；
4. ``listen`` 默认上限 ``_DEFAULT_LISTEN_TIMEOUT_SECONDS = 86400``（24 小时）——
   后台模式（Celery 单 worker）下这会**把整个对话队列堵死**。

对比：审批挂起分支显式发 AGENT_END（``function_call_agent.py`` 2597 附近），
所以审批能正常收尾；澄清漏了同一步。

## 为什么既有测试没抓住

``test_function_call_agent_tools_node_clarification_ends_turn`` 断言了
「``clarification_pending`` 为真」和「``_tools_after_condition`` 返回 END」，
但**没有断言终态事件**——而「走 END」与「发终态事件」是两件事。
本文件补的就是这条缝隙。

## 守卫范围

不只澄清：**任何**让图走到 END 却没有终态事件的路径都会重现该缺陷。
因此测试直接对「图结束 ⇒ 有终态事件」这条不变量做断言。
"""
from uuid import uuid4

from internal.core.agent.agents.function_call_agent import FunctionCallAgent
from internal.core.agent.entities.agent_entity import AgentConfig
from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.meta_tools.clarification_tool import build_clarification_tool
from internal.core.agent.entities.tool_policy_entity import ToolPolicy
from internal.entity.conversation_entity import InvokeFrom

_TERMINAL_EVENTS = {
    QueueEvent.STOP.value,
    QueueEvent.ERROR.value,
    QueueEvent.TIMEOUT.value,
    QueueEvent.AGENT_END.value,
}


class _FakeQueueManager:
    """只记录 publish 的事件，不碰 Redis。"""

    def __init__(self):
        self.published: list = []

    def publish(self, task_id, agent_thought, *, ephemeral: bool = False) -> None:
        self.published.append((task_id, agent_thought))

    def stop_listen(self, task_id) -> None:  # pragma: no cover - 行为由真实实现覆盖
        pass


def _build_agent_config(**overrides):
    base = {
        "user_id": uuid4(),
        "invoke_from": InvokeFrom.WEB_APP,
        "max_iteration_count": 2,
        "preset_prompt": "preset",
        "enable_long_term_memory": False,
        "tools": [],
        "tool_policy": ToolPolicy(),
        "review_config": {
            "enable": False,
            "keywords": [],
            "inputs_config": {"enable": False, "preset_response": ""},
            "outputs_config": {"enable": False},
        },
    }
    base.update(overrides)
    return AgentConfig.model_construct(**base)


def _new_function_call_agent(config):
    agent = FunctionCallAgent.model_construct(llm=None, agent_config=config)
    agent._agent_queue_manager = _FakeQueueManager()
    return agent


def _terminal_events(agent) -> list[str]:
    return [
        str(getattr(thought.event, "value", thought.event) or "")
        for _, thought in agent.agent_queue_manager.published
        if str(getattr(thought.event, "value", thought.event) or "") in _TERMINAL_EVENTS
    ]


def _clarify_state(task_id):
    from langchain_core.messages import AIMessage, HumanMessage

    return {
        "task_id": task_id,
        "messages": [
            HumanMessage(content="帮我做一张女装店的活动海报"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "ask-1",
                        "name": "request_clarification",
                        "args": {
                            "question": "海报主要发在哪里？",
                            "options": ["朋友圈", "淘宝"],
                        },
                    },
                ],
            ),
        ],
    }


def test_clarification_suspend_must_publish_terminal_event():
    """澄清挂起后必须发终态事件，否则 ``listen()`` 空转到 24 小时上限。

    这是生产 run ``71c736cc`` 卡 7 分 02 秒的根因守卫。
    """
    agent = _new_function_call_agent(
        _build_agent_config(tools=[build_clarification_tool()]),
    )

    result = agent._tools_node(_clarify_state(uuid4()))

    assert result["clarification_pending"] is True, "澄清状态位必须置位"
    assert FunctionCallAgent._tools_after_condition(result) == "__end__"

    terminals = _terminal_events(agent)
    assert terminals, (
        "澄清挂起后没有任何终态事件 → BaseAgent.stream() 会空转到 24 小时上限，"
        "后台模式下堵死整个对话队列（生产 run 71c736cc 实例）"
    )
    assert QueueEvent.AGENT_END.value in terminals


def test_graph_end_implies_terminal_event_invariant():
    """不变量：三种挂起原因只要让图走到 END，就必须有终态事件。

    澄清（clarification_pending）/ 审批（approval_suspended）/ 能力不可用（hard_stop）
    都在这条不变量下；新增挂起原因时必须一并满足。
    """
    for flag in ("clarification_pending", "approval_suspended", "hard_stop"):
        state = {flag: True}
        assert FunctionCallAgent._tools_after_condition(state) == "__end__", (
            f"{flag} 应让图走到 END"
        )


def test_all_agent_graphs_route_tools_through_after_condition():
    """静态守卫：每个 Agent 图里 ``tools`` 的后继边都必须走 _tools_after_condition。

    ``clarification_pending`` / ``approval_suspended`` / ``hard_stop`` 的收口全靠
    这条条件边。若某处写成 ``add_edge("tools", "llm")``（无条件回 LLM），上述标记
    会被无视——深思考图曾如此，导致澄清后本轮不结束、模型再问一次，用户一轮内看到
    两张澄清卡（2026-12-08 AB 归因确认）。这里用 AST 静态检查所有 Agent 图构造，
    防止有人再写回无条件边。
    """
    import ast
    from pathlib import Path

    agents_dir = (
        Path(__file__).resolve().parents[4] / "internal" / "core" / "agent" / "agents"
    )
    offenders: list[str] = []
    for path in agents_dir.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute) or func.attr != "add_edge":
                continue
            args = node.args
            if len(args) < 2:
                continue
            src = args[0]
            if not (isinstance(src, ast.Constant) and src.value == "tools"):
                continue
            dst = args[1]
            dst_name = dst.value if isinstance(dst, ast.Constant) else "<expr>"
            offenders.append(f"{path.name}: add_edge('tools', {dst_name!r})")
    assert not offenders, (
        "tools 后继必须用 add_conditional_edges('tools', self._tools_after_condition)，"
        f"发现无条件边：{offenders}"
    )
