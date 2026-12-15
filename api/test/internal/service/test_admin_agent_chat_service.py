"""管理端对话编排测试（设计 §6.1）。

用替身隔离真实 LLM 与 DB，只验证编排契约：
1. 身份：非属主/停用 Agent 直接拒绝（不进模型）；
2. 工具循环：LLM 请求工具 → 执行 → 回灌 → 产出最终答复；
3. 落库：user / assistant(tool_calls) / tool 三类消息都要落；
4. 上限保护：LLM 反复请求工具时中止，不无限循环。
"""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.entity.admin_agent_entity import AdminAgentPrincipal, AutomationLevel
from internal.entity.memory_recall_entity import MemoryRecallOutcome
from internal.exception import FailException
from internal.service.admin_agent_chat_service import (
    MAX_TOOL_ITERATIONS,
    AdminAgentChatService,
)


class _FakeTool:
    def __init__(self, name):
        self.name = name
        self.calls = []

    def invoke(self, args):
        self.calls.append(args)
        return json.dumps({"ok": True, "board": "builtin_tool", "outcome": "executed"})


def _validation_error() -> Exception:
    """构造一个真实的 pydantic `ValidationError`（入参不合法）。"""
    from pydantic import BaseModel, ValidationError

    class _Args(BaseModel):
        action: str

    try:
        _Args()  # 缺必填字段
    except ValidationError as exc:
        return exc
    raise AssertionError("应当抛出 ValidationError")


class _GuidanceTool:
    """入参缺 ``action`` 时抛 `ValidationError`（模拟 `_run` 之前的校验），

    入参合法时正常返回——用于验证模型能在同一轮内据可读 error 改正重试。
    """

    def __init__(self, name):
        self.name = name
        self.calls = []

    def invoke(self, args):
        self.calls.append(args)
        if not (args or {}).get("action"):
            raise _validation_error()
        return json.dumps({"ok": True, "board": "builtin_tool", "outcome": "executed"})


class _FakeLLM:
    """按脚本产出若干轮 AI 消息，最后一轮不带 tool_calls。"""

    def __init__(self, scripted):
        self._scripted = list(scripted)
        self.bound_tools = []
        self.invocations = []

    def bind_tools(self, tools):
        self.bound_tools = tools
        return self

    def invoke(self, messages):
        self.invocations.append(messages)
        return self._scripted.pop(0)


def _principal():
    return AdminAgentPrincipal(
        admin_user_id=uuid4(),
        agent_id=uuid4(),
        agent_name="运维 Agent",
        effective_permissions=frozenset({"builtin_tool:read"}),
        automation_policy={"builtin_tool": AutomationLevel.AUTONOMOUS},
    )


def _service(principal, llm, tools):
    service = AdminAgentChatService.__new__(AdminAgentChatService)
    service.get_principal = lambda **kwargs: principal
    service._build_model = lambda: llm
    service._build_tools = lambda p: tools
    service._build_system_prompt = (
        lambda p, prompt_key, *, memory_text="", remaining_run_tokens=0: "系统提示词"
    )
    service._recall_memory = lambda **kw: MemoryRecallOutcome()
    service._write_memory = lambda **kw: None
    service._persist = []
    service.append_message = lambda **kwargs: service._persist.append(kwargs) or SimpleNamespace(id=uuid4())
    service._history_for = lambda conversation_id: []
    service._resolve_conversation = lambda **kwargs: SimpleNamespace(id=uuid4())
    # 必须一并替换 `_load_agent`：真实实现会经 AdminAgentService 触库
    service._load_agent = lambda agent_id, admin_user_id: SimpleNamespace(prompt_key=None)
    # L1：chat 的 finally 会调 record_usage；未替换会落到真实 AdminAgentBudgetGate
    # 触 current_app.extensions["redis"]（测试环境不应依赖）
    service._budget_gate = lambda: SimpleNamespace(
        check_and_record=lambda *a, **k: None,
        record_usage=lambda *a, **k: None,
    )
    return service


def test_tool_loop_executes_tool_and_returns_answer():
    llm = _FakeLLM(
        [
            SimpleNamespace(content="", tool_calls=[{"name": "admin_builtin_tool", "args": {"action": "list"}, "id": "c1"}]),
            SimpleNamespace(content="已查看现状：1 个工具处于启用状态。", tool_calls=[]),
        ]
    )
    tool = _FakeTool("admin_builtin_tool")
    service = _service(_principal(), llm, [tool])

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="看看内置工具现状",
        )
    )

    assert tool.calls == [{"action": "list"}]
    body = "".join(frames)
    assert "已查看现状" in body
    # 三类消息都要落库
    roles = [item["role"] for item in service._persist]
    assert roles == ["user", "tool", "assistant"]


def test_unknown_agent_reports_error_frame_without_calling_model():
    """未知 Agent：不调模型，且以 error 帧结束（不逃出生成器）。"""
    llm = _FakeLLM([])
    service = _service(None, llm, [])
    service.get_principal = lambda **kwargs: None

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=[],
            query="hi",
        )
    )

    body = "".join(frames)
    assert "event: error" in body
    assert "不存在" in body or "不可用" in body
    assert llm.invocations == [], "未知 Agent 不得调用模型"


def test_tool_loop_aborts_on_excessive_iterations():
    looping = [
        SimpleNamespace(content="", tool_calls=[{"name": "admin_builtin_tool", "args": {}, "id": f"c{i}"}])
        for i in range(20)
    ]
    llm = _FakeLLM(looping)
    service = _service(_principal(), llm, [_FakeTool("admin_builtin_tool")])

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="循环",
        )
    )

    body = "".join(frames)
    assert "event: error" in body
    assert str(MAX_TOOL_ITERATIONS) in body
    assert llm.invocations and len(llm.invocations) <= MAX_TOOL_ITERATIONS + 1


def test_build_tools_wires_execution_service_that_has_run():
    """D1 唯一自动防线：真实装配出的工具必须持有**有 `run` 的执行服务**。

    历史缺陷：`_build_tools` 曾把 `BoardToolExecutor()` 当 `execution_service`
    传入，而它只有 `assert_allowed` / `requires_draft` / `execute`，**没有
    `run`**；`chat_tools` 调用 `self.execution_service.run(...)` 会抛
    `AttributeError`，任何工具调用都让整轮对话以 error 帧结束。
    """
    from internal.service.admin_agent_execution_service import (
        AdminAgentExecutionService,
    )

    service = AdminAgentChatService.__new__(AdminAgentChatService)
    service.db = SimpleNamespace(session=object())

    tools = service._build_tools(_principal())

    assert tools, "必须装配出至少一个板块工具"
    for tool in tools:
        assert isinstance(tool.execution_service, AdminAgentExecutionService)
        assert callable(getattr(tool.execution_service, "run", None))


def test_model_build_failure_emits_error_frame_without_raising():
    """D2：构造阶段异常必须转成 `event: error` 帧，不得逃出 SSE 生成器。

    `_build_model` 在公共 AI 配置关闭本 feature 时抛 `FailException`；若它
    位于 try 之外，异常会逃出生成器（客户端断流、拿不到 error 帧）。
    """
    service = _service(_principal(), _FakeLLM([]), [])

    def _boom():
        raise FailException("公共 AI 配置未启用 admin_agent")

    service._build_model = _boom

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="hi",
        )
    )

    body = "".join(frames)
    assert "event: error" in body


def test_history_for_pairs_tool_calls_with_tool_messages(monkeypatch):
    """D3：TOOL 行必须还原为「AIMessage(tool_calls) + ToolMessage」成对结构。

    历史缺陷：TOOL 行曾被还原为**孤立**的 `ToolMessage`（前面没有携同 id
    `tool_calls` 的 `AIMessage`），多轮续聊会被 OpenAI 兼容接口 4xx 拒收。
    """
    from langchain_core.messages import AIMessage, ToolMessage

    import internal.service.admin_agent_conversation_service as conversations

    rows = [
        SimpleNamespace(role="user", content="看看内置工具", tool_calls=[]),
        SimpleNamespace(
            role="tool",
            content='{"call": ...}',
            tool_calls=[
                {
                    "call": {"name": "admin_builtin_tool", "args": {"action": "list"}, "id": "c1"},
                    "result": '{"ok": true}',
                },
                {
                    "call": {"name": "admin_builtin_tool", "args": {"action": "list"}, "id": "c2"},
                    "result": '{"ok": true}',
                },
            ],
        ),
        # assistant 行带 tool_calls，但还原时必须**只还原文本**（不得产生悬空 tool_calls）
        SimpleNamespace(
            role="assistant",
            content="已查看现状。",
            tool_calls=[
                {"name": "admin_builtin_tool", "args": {"action": "list"}, "id": "c1"},
                {"name": "admin_builtin_tool", "args": {"action": "list"}, "id": "c2"},
            ],
        ),
    ]

    class _StubConversations:
        def __init__(self, db):
            self.db = db

        def list_messages(self, *, conversation_id):
            return rows

    monkeypatch.setattr(
        conversations, "AdminAgentConversationService", _StubConversations
    )

    service = AdminAgentChatService.__new__(AdminAgentChatService)
    service.db = object()

    history = service._history_for(uuid4())

    answered_ids: set[str] = set()
    for message in history:
        if isinstance(message, AIMessage):
            for call in message.tool_calls or []:
                answered_ids.add(call.get("id"))
        elif isinstance(message, ToolMessage):
            assert message.tool_call_id in answered_ids, (
                f"孤立 ToolMessage：{message.tool_call_id} 无前置 AIMessage"
            )

    assert [m.tool_call_id for m in history if isinstance(m, ToolMessage)] == ["c1", "c2"]


def test_permission_error_from_principal_skips_model():
    """非属主：`get_principal` 抛 `PermissionError` 时模型**零调用**，且转 error 帧。

    该异常来自身份解析阶段（try 内的第一步）。必须转成 error 帧而非逃出
    生成器——否则会被 `support._sse_response` 的通用兜底改写成另一套结构。
    """
    llm = _FakeLLM([])
    service = _service(None, llm, [])

    def _deny(**kwargs):
        raise PermissionError("Agent 不存在或非属主")

    service.get_principal = _deny

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=[],
            query="hi",
        )
    )

    body = "".join(frames)
    assert "event: error" in body
    assert "非属主" in body
    assert llm.invocations == [], "非属主不得调用模型"


def test_invalid_tool_args_do_not_break_chat_and_model_can_recover():
    """I-1：工具入参校验失败（`ValidationError`，逃出 `_run`）不得中断对话。

    历史上该异常会穿透工具边界 → chat 的 `except Exception` → 整轮以
    "对话失败" error 帧结束，模型失去自我纠正机会。修复后同一轮里模型应能
    看到可读 error 结果并改正重试，最终仍产出 answer。
    """
    llm = _FakeLLM(
        [
            # 第一次：入参非法（缺 action）→ 工具抛 ValidationError
            SimpleNamespace(content="", tool_calls=[{"name": "admin_builtin_tool", "args": {}, "id": "c1"}]),
            # 第二次：模型据 error 结果改正后重试成功
            SimpleNamespace(content="", tool_calls=[{"name": "admin_builtin_tool", "args": {"action": "list"}, "id": "c2"}]),
            SimpleNamespace(content="已按合法入参重试完成。", tool_calls=[]),
        ]
    )
    invalid_tool = _GuidanceTool("admin_builtin_tool")
    service = _service(_principal(), llm, [invalid_tool])

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="先给个坏入参",
        )
    )

    body = "".join(frames)
    # 对话不中断：不出现链路级"对话失败"error 帧，且最终答案照常产出
    assert "对话失败" not in body
    assert "event: answer" in body
    assert "已按合法入参重试完成。" in body
    # 工具结果里带可读 error（模型据此改正）
    tool_messages = [item for item in service._persist if item["role"] == "tool"]
    assert tool_messages, "工具调用必须落库"
    assert "入参不合法" in tool_messages[0]["content"]
    assert llm.invocations, "模型必须被继续调用以纠正重试"


def test_tool_loop_still_works_with_valid_and_missing_tools():
    """回归：合法工具与未知工具路径仍按原语义产出 tool 事件。"""
    llm = _FakeLLM(
        [
            SimpleNamespace(
                content="",
                tool_calls=[
                    {"name": "admin_builtin_tool", "args": {"action": "list"}, "id": "c1"},
                    {"name": "admin_nope", "args": {}, "id": "c2"},
                ],
            ),
            SimpleNamespace(content="完成。", tool_calls=[]),
        ]
    )
    tool = _FakeTool("admin_builtin_tool")
    service = _service(_principal(), llm, [tool])

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="混合调用",
        )
    )

    body = "".join(frames)
    assert body.count("event: tool") == 2
    assert "未知工具" in body
    assert "完成。" in body


def test_resume_rejects_conversation_of_another_agent():
    """M-3：续聊必须校验会话属于当前 Agent，否则以 error 帧结束。"""

    class _StubConversations:
        def __init__(self, db):
            self.db = db

        def get_conversation(self, conversation_id, *, admin_user_id):
            return SimpleNamespace(id=conversation_id, admin_agent_id=uuid4())

    import internal.service.admin_agent_conversation_service as conversations

    original = conversations.AdminAgentConversationService
    conversations.AdminAgentConversationService = _StubConversations
    try:
        llm = _FakeLLM([])
        service = AdminAgentChatService.__new__(AdminAgentChatService)
        service.db = object()
        service.get_principal = lambda **kwargs: _principal()
        service._build_model = lambda: llm
        service._build_tools = lambda p: []
        service._build_system_prompt = (
            lambda p, prompt_key, *, memory_text="", remaining_run_tokens=0: "系统提示词"
        )
        service._recall_memory = lambda **kw: MemoryRecallOutcome()
        service._write_memory = lambda **kw: None
        service._load_agent = lambda agent_id, admin_user_id: SimpleNamespace(prompt_key=None)

        frames = list(
            service.chat(
                agent_id=uuid4(),
                admin_user_id=uuid4(),
                admin_permissions=["builtin_tool:read"],
                query="续聊别的 Agent 的会话",
                conversation_id=uuid4(),
            )
        )
    finally:
        conversations.AdminAgentConversationService = original

    body = "".join(frames)
    assert "event: error" in body
    assert "不属于该 Agent" in body
    assert llm.invocations == [], "会话归属不匹配不得调用模型"


def test_chat_injects_admin_memory_into_system_prompt(monkeypatch):
    """召回文本必须进入 system prompt（否则读路径等于没接）。"""
    llm = _FakeLLM([SimpleNamespace(content="好的。", tool_calls=[])])
    service = _service(_principal(), llm, [])
    captured = {}

    def _fake_build_prompt(p, prompt_key, *, memory_text="", remaining_run_tokens=0):
        captured["memory_text"] = memory_text
        return "系统提示词"

    service._build_system_prompt = _fake_build_prompt
    service._recall_memory = lambda **kw: MemoryRecallOutcome(text="管理员上次说过：偏好简洁")

    list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="你好",
        )
    )

    assert "偏好简洁" in captured["memory_text"], "召回文本必须注入提示词"


def test_chat_emits_memory_confirmation_frame_when_confidential_withheld():
    """命中机密记忆未授权时必须发确认卡片帧（payload 与用户端同形状）。"""
    llm = _FakeLLM([SimpleNamespace(content="好的。", tool_calls=[])])
    service = _service(_principal(), llm, [])
    outcome = MemoryRecallOutcome(
        text="（系统提示：本次命中 1 条机密记忆（手机号）…）",
        withheld=[
            {
                "memory_id": "m1",
                "types": ["phone"],
                "label": "手机号",
                "preview": "我的手机号是 [PHONE_REDACTED]",
            }
        ],
        confirmation_id="conf-admin-1",
    )
    service._recall_memory = lambda **kw: outcome

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="我的手机号是多少",
        )
    )

    body = "".join(frames)
    assert "event: memory_confirmation_required" in body
    payload_line = [f for f in frames if "memory_confirmation_required" in f][0]
    payload = json.loads(payload_line.split("data:", 1)[1])
    assert payload["confirmation_id"] == "conf-admin-1"
    assert payload["count"] == 1
    assert payload["memory_items"][0]["memory_id"] == "m1"
    # 脱敏预览不得包含原始号码
    assert "13812345678" not in payload_line


def test_chat_without_withheld_does_not_emit_confirmation_frame():
    """没有待确认条目时不得多发帧（避免前端空卡片）。"""
    llm = _FakeLLM([SimpleNamespace(content="好的。", tool_calls=[])])
    service = _service(_principal(), llm, [])
    service._recall_memory = lambda **kw: MemoryRecallOutcome(text="普通记忆")

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="你好",
        )
    )

    assert "memory_confirmation_required" not in "".join(frames)


def test_chat_writes_admin_memory_after_answer():
    """答后必须写入记忆（带 query 与 ai_response）。"""
    llm = _FakeLLM([SimpleNamespace(content="回答内容", tool_calls=[])])
    service = _service(_principal(), llm, [])
    captured = {}

    service._recall_memory = lambda **kw: MemoryRecallOutcome()
    service._write_memory = lambda **kw: captured.update(kw)

    list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="记住我偏好简洁",
        )
    )

    assert captured.get("query") == "记住我偏好简洁"
    assert captured.get("ai_response") == "回答内容"


def test_memory_recall_failure_does_not_break_chat():
    """召回失败必须不影响对话（fail-open）。"""
    llm = _FakeLLM([SimpleNamespace(content="正常回答", tool_calls=[])])
    service = _service(_principal(), llm, [])

    def _boom(**kwargs):
        raise RuntimeError("memory down")

    service._recall_memory = _boom

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="你好",
        )
    )

    body = "".join(frames)
    assert "event: answer" in body
    assert "正常回答" in body


def test_memory_write_failure_does_not_break_chat():
    llm = _FakeLLM([SimpleNamespace(content="正常回答", tool_calls=[])])
    service = _service(_principal(), llm, [])

    def _boom(**kwargs):
        raise RuntimeError("write down")

    service._recall_memory = lambda **kw: MemoryRecallOutcome()
    service._write_memory = _boom

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="你好",
        )
    )

    body = "".join(frames)
    assert "event: answer" in body
    assert "event: end" in body


def test_budget_exceeded_reports_error_frame_without_calling_model():
    """预算闸门拒绝（ADMIN-P4 T2）：不调模型，以 error 帧结束。

    闸门文案（额度耗尽）必须原样透出，不得被 `except Exception` 改写成
    "对话失败：…"——否则管理员看不到"哪个周期额度用完"。
    """
    from internal.core.admin_agent_budget import AdminAgentBudgetExceeded

    class _BoomGate:
        def check_and_record(self, *args, **kwargs):
            raise AdminAgentBudgetExceeded(
                "预算闸门: daily_executions 周期额度已用完（10/10）"
            )

    llm = _FakeLLM([])
    service = _service(_principal(), llm, [])
    service._budget_gate = lambda: _BoomGate()

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="执行一次盘点",
        )
    )

    body = "".join(frames)
    assert "event: error" in body
    assert "额度已用完" in body
    assert "对话失败" not in body
    assert llm.invocations == [], "预算超限时不得调用模型"


def test_build_tools_assembles_mcp_tools_with_identity_when_configured(monkeypatch):
    """配置 ASSISTANT_MCP_BINDINGS 时，_build_tools 装配 MCP 工具并注入身份签名。

    ADMIN-P5 装配契约（设计 §7.2）：MCP 工具与板块工具同场装配；传给
    McpToolFactory 的 binding 是**运行时副本**（带 `_principal_token`），
    原配置不被污染。
    """
    import internal.context as ctx
    from internal.core.admin_agent_mcp_identity import PRINCIPAL_TOKEN_FIELD
    from internal.core.tools.mcp_tools.providers.mcp_tool_factory import McpToolFactory

    captured = {}

    def _fake_get_tools(self, mcp_bindings, mcp_tool_snapshots=None):
        captured["bindings"] = mcp_bindings
        return [_FakeTool("mcp__global_mcp__weather")]

    monkeypatch.setattr(McpToolFactory, "get_tools", _fake_get_tools)
    monkeypatch.setattr(
        ctx,
        "_app_container",
        SimpleNamespace(
            config={
                "ASSISTANT_MCP_BINDINGS": [
                    {
                        "name": "global-mcp",
                        "transport": "streamable_http",
                        "url": "https://mcp.example.com",
                        "enabled": True,
                        # 管理端 Agent 安全闸门（2026-11-06）：MCP 必须显式声明
                        # 「已验证 principal + 所需权限」，否则默认不装配。
                        "admin_agent_principal_verified": True,
                        "admin_agent_required_permission": "builtin_tool:read",
                    }
                ]
            }
        ),
    )

    service = AdminAgentChatService.__new__(AdminAgentChatService)
    service.db = SimpleNamespace(session=object())
    tools = service._build_tools(_principal())

    names = [getattr(t, "name", "") for t in tools]
    assert "admin_builtin_tool" in names, "板块工具仍应装配"
    assert "mcp__global_mcp__weather" in names, "MCP 工具应装配"

    assert captured["bindings"], "必须调用 McpToolFactory 装配 MCP 工具"
    assert PRINCIPAL_TOKEN_FIELD in captured["bindings"][0], "binding 副本须带身份签名"
    # 原配置不被污染：内部字段只存在于装配期运行时副本
    assert PRINCIPAL_TOKEN_FIELD not in ctx._app_container.config["ASSISTANT_MCP_BINDINGS"][0]


def test_build_tools_without_mcp_config_keeps_board_tools_only(monkeypatch):
    """未配置 ASSISTANT_MCP_BINDINGS 时，_build_tools 不装配 MCP（fail closed）。"""
    from internal.core.tools.mcp_tools.providers.mcp_tool_factory import McpToolFactory

    calls = []

    def _fake_get_tools(self, mcp_bindings, mcp_tool_snapshots=None):
        calls.append(mcp_bindings)
        return []

    monkeypatch.setattr(McpToolFactory, "get_tools", _fake_get_tools)

    service = AdminAgentChatService.__new__(AdminAgentChatService)
    service.db = SimpleNamespace(session=object())
    tools = service._build_tools(_principal())

    assert calls == [], "未配置 MCP 不得触发 MCP 装配"
    names = [getattr(t, "name", "") for t in tools]
    assert names, "板块工具必须装配"
    assert all(not n.startswith("mcp__") for n in names)


def test_tool_loop_records_accumulated_tokens_after_convergence():
    """L1：工具循环收敛后，本轮累计 token 必须写回预算闸门。

    断链背景：`record_usage` 的 token 项此前无调用方传 tokens，
    导致 daily_tokens/monthly_tokens 配置永不生效。
    """
    class _UsageLLM:
        def __init__(self):
            self._scripted = [
                SimpleNamespace(
                    content="",
                    tool_calls=[{"name": "admin_builtin_tool", "args": {"action": "list"}, "id": "c1"}],
                    usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
                ),
                SimpleNamespace(
                    content="完成",
                    tool_calls=[],
                    usage_metadata={"input_tokens": 200, "output_tokens": 30, "total_tokens": 230},
                ),
            ]

        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            return self._scripted.pop(0)

    recorded = {}

    class _RecordingGate:
        def check_and_record(self, *args, **kwargs):
            return None

        def record_usage(self, agent_id, budget_config, *, tokens=0, executions_delta=1):
            recorded["agent_id"] = agent_id
            recorded["tokens"] = tokens

    llm = _UsageLLM()
    tool = _FakeTool("admin_builtin_tool")
    service = _service(_principal(), llm, [tool])
    service._budget_gate = lambda: _RecordingGate()
    service._load_agent = lambda agent_id, admin_user_id: SimpleNamespace(
        prompt_key=None, budget_config={"daily_tokens": 100000}
    )

    list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="盘点工具",
        )
    )

    assert recorded.get("tokens") == 350, f"应累计 120+230=350，实际 {recorded.get('tokens')}"


def test_chat_records_execution_exactly_once():
    """执行次数只记一次：入口 ``check_and_record`` 记一次，finally 不得翻倍。

    历史缺陷：入口 ``check_and_record``（内档 executions=1）已记一次执行，
    chat 的 finally 又调 ``record_usage`` 补记 token，而 ``record_usage``
    无条件 incr executions，导致每次对话执行数被记两次。
    """
    recorded = {"check": 0, "executions_delta": []}

    class _RecordingGate:
        def check_and_record(self, *args, **kwargs):
            recorded["check"] += 1

        def record_usage(self, agent_id, budget_config, *, tokens=0, executions_delta=1):
            recorded["executions_delta"].append(executions_delta)

    llm = _FakeLLM([SimpleNamespace(content="你好", tool_calls=[])])
    service = _service(_principal(), llm, [])
    service._budget_gate = lambda: _RecordingGate()

    list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="你好",
        )
    )

    assert recorded["check"] == 1, "入口应校验并记一次执行"
    assert recorded["executions_delta"] == [0], (
        "finally 补记 token 时必须传 executions_delta=0，避免执行次数翻倍"
    )


def test_token_usage_recorded_when_tool_loop_interrupted():
    """L1 中断路径：工具循环抛异常提前退出时，已累计 token 仍按当前值记账。

    工具循环第 N 轮成功产出的 token 必须写回预算闸门——即便后续轮次抛
    `FailException`（超轮次）或其它异常中断，finally 也须把 ``usage_state``
    已累计值交给 ``record_usage``，否则成本统计会漏掉中断那一段。
    """
    class _InterruptingLLM:
        def __init__(self):
            self._round = 0

        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            self._round += 1
            if self._round > 1:
                raise RuntimeError("模型中断")
            return SimpleNamespace(
                content="",
                tool_calls=[{"name": "admin_builtin_tool", "args": {"action": "list"}, "id": "c1"}],
                usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            )

    recorded = {}

    class _RecordingGate:
        def check_and_record(self, *args, **kwargs):
            return None

        def record_usage(self, agent_id, budget_config, *, tokens=0, executions_delta=1):
            recorded["tokens"] = tokens
            recorded["executions_delta"] = executions_delta

    llm = _InterruptingLLM()
    tool = _FakeTool("admin_builtin_tool")
    service = _service(_principal(), llm, [tool])
    service._budget_gate = lambda: _RecordingGate()
    service._load_agent = lambda agent_id, admin_user_id: SimpleNamespace(
        prompt_key=None, budget_config={"daily_tokens": 100000}
    )

    list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="盘点工具",
        )
    )

    assert recorded.get("tokens") == 120, (
        f"中断前已累计 120 token 必须记账，实际 {recorded.get('tokens')}"
    )
    assert recorded.get("executions_delta") == 0, "补记 token 时不得重复计执行"


def test_per_run_tokens_exceeded_interrupts_loop():
    """ADMIN-P4 T6：单次唤醒 token 硬顶——循环内累计超过 per_run_tokens 即中断。

    ``budget_config.per_run_tokens`` 是**单次唤醒**的硬上限（区别于日/月周期额度）：
    每轮累计后若 ``usage_state["tokens"] >= per_run_limit``，立即抛
    ``FailException`` 中断循环，最终以 error 帧透出"上限"文案。
    """
    class _HeavyLLM:
        def __init__(self):
            self.rounds = 0

        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            self.rounds += 1
            return SimpleNamespace(
                content="",
                tool_calls=[
                    {"name": "admin_builtin_tool", "args": {"action": "list"}, "id": f"c{self.rounds}"}
                ],
                usage_metadata={"input_tokens": 500, "output_tokens": 100, "total_tokens": 600},
            )

    llm = _HeavyLLM()
    service = _service(_principal(), llm, [_FakeTool("admin_builtin_tool")])
    service._load_agent = lambda agent_id, admin_user_id: SimpleNamespace(
        prompt_key=None, budget_config={"per_run_tokens": 1000}
    )

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="无限调工具",
        )
    )

    body = "".join(frames)
    assert "event: error" in body
    assert "上限" in body
    assert llm.rounds <= 3, f"超单次上限应立即中断，实际轮数 {llm.rounds}"


def test_system_prompt_includes_remaining_per_run_budget(monkeypatch):
    """ADMIN-P4 T7：单次唤醒剩余额度须注入系统提示词。

    提示词构建早于 ``usage_state`` 创建，因此剩余额度只能取
    ``budget_config.per_run_tokens``（本次唤醒额度）而非实时累计值。
    """
    import internal.service.admin_agent_prompt_service as prompt_module

    class _StubPromptService:
        def build_system_prompt(self, principal, *, prompt_key=None):
            return "基础提示词"

    monkeypatch.setattr(prompt_module, "AdminAgentPromptService", _StubPromptService)

    llm = _FakeLLM([SimpleNamespace(content="好的", tool_calls=[])])
    service = _service(_principal(), llm, [])
    # 替身把 `_build_system_prompt` 换成了常量，这里恢复真实实现以验证文案与接线。
    service._build_system_prompt = (
        lambda p, pk, *, memory_text="", remaining_run_tokens=0: AdminAgentChatService._build_system_prompt(
            service,
            p,
            pk,
            memory_text=memory_text,
            remaining_run_tokens=remaining_run_tokens,
        )
    )
    service._load_agent = lambda agent_id, admin_user_id: SimpleNamespace(
        prompt_key=None, budget_config={"per_run_tokens": 4000}
    )

    list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["builtin_tool:read"],
            query="你好",
        )
    )

    assert llm.invocations, "模型必须被调用"
    system_prompt = llm.invocations[0][0].content
    assert "4000" in system_prompt, f"剩余额度须注入提示词，实际：{system_prompt}"
    assert "下次唤醒" in system_prompt, f"须提示可安排下次唤醒，实际：{system_prompt}"


def test_build_tools_skips_mcp_binding_without_principal_verification(monkeypatch):
    """未声明 admin_agent_principal_verified 的全局 MCP 不得装配。

    P0 安全断链：管理端 Agent 曾无条件装配全局 ASSISTANT_MCP_BINDINGS，
    使用静态凭证绕过 granted_permissions；此测试锁定 fail-closed 行为。
    """
    import internal.context as ctx
    from internal.core.tools.mcp_tools.providers.mcp_tool_factory import McpToolFactory

    calls = []

    def _fake_get_tools(self, mcp_bindings, mcp_tool_snapshots=None):
        calls.append(mcp_bindings)
        return []

    monkeypatch.setattr(McpToolFactory, "get_tools", _fake_get_tools)
    monkeypatch.setattr(
        ctx,
        "_app_container",
        SimpleNamespace(
            config={
                "ASSISTANT_MCP_BINDINGS": [
                    {
                        "name": "unverified-mcp",
                        "transport": "streamable_http",
                        "url": "https://mcp.example.com",
                        "enabled": True,
                    }
                ]
            }
        ),
    )

    service = AdminAgentChatService.__new__(AdminAgentChatService)
    service.db = SimpleNamespace(session=object())
    tools = service._build_tools(_principal())

    assert calls == [], "未验证 principal 的 MCP 必须跳过装配"
    assert all(not getattr(tool, "name", "").startswith("mcp__") for tool in tools)


def test_chat_cancel_check_stops_before_model_call():
    """run 底座停止联动：cancel_check 命中时立即结束，不校验身份/不调模型。"""
    llm = _FakeLLM([])
    service = _service(None, llm, [])

    frames = list(
        service.chat(
            agent_id=uuid4(),
            admin_user_id=uuid4(),
            admin_permissions=["agent_pool:manage"],
            query="看看现状",
            cancel_check=lambda: True,
        )
    )

    body = "".join(frames)
    assert "event: error" in body
    assert "对话已取消" in body
    assert llm.invocations == []
