"""阶段 2b：审批挂起流程（登记 suspended → 结束本轮，确认后由复活轨道续跑）。

覆盖：

1. 开关开启时，等待窗口耗尽且仍未决 → 返回 suspend 并登记 ``resume_context.suspended``；
2. 开关关闭时行为不变（timeout → 既有安全默认）；
3. 挂起模式把阻塞窗口收窄为短宽限（不再等满 600s）；
4. 末次竞态：窗口耗尽瞬间用户已确认/取消 → 按最新状态返回，不挂起；
5. 登记失败 → 回退 timeout（既有语义）并记日志；
6. 工具节点挂起分支：闭合全部未决 tool_calls、不执行工具、不发授权、结束本轮。
"""

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.constants import END

from internal.core.agent.agents.function_call_agent import (
    FunctionCallAgent,
    _confirmation_suspend_enabled,
)
from internal.core.agent.entities.agent_entity import AgentConfig
from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.entities.tool_policy_entity import ToolPolicy
from internal.entity.conversation_entity import InvokeFrom
from internal.extension.database_extension import db


@contextmanager
def _fake_app_session_scope():
    yield None


def _patch_session_scope(monkeypatch) -> None:
    monkeypatch.setattr(
        "internal.lib.runtime_context.app_session_scope", _fake_app_session_scope
    )


def _patch_wait_env(monkeypatch, confirmation, *, suspend_enabled):
    """替身：等待窗口内的 DB 轮询（返回同一条确认记录）+ 挂起开关。"""

    class _Query:
        def filter_by(self, **_kwargs):
            return self

        def one_or_none(self):
            return confirmation

    @contextmanager
    def _fake_auto_commit():
        yield SimpleNamespace(query=lambda _model: _Query())

    monkeypatch.setattr(db, "sync_auto_commit", _fake_auto_commit)
    _patch_session_scope(monkeypatch)
    monkeypatch.setattr(
        "internal.core.agent.agents.function_call_agent._confirmation_suspend_enabled",
        lambda: suspend_enabled,
    )
    monkeypatch.setattr(
        "internal.core.agent.agents.function_call_agent._consume_redirect",
        lambda _cid: "",
    )


def _wait_agent(*, grace: float = 5.0):
    agent = SimpleNamespace(
        agent_config=SimpleNamespace(checkpoint_thread_id="conv:abc"),
        _resolve_tool_session_context=lambda _state: ("abc", ""),
        _CONFIRMATION_WAIT_SECONDS=600,
        _CONFIRMATION_POLL_INTERVAL_SECONDS=0.01,
        _CONFIRMATION_SUSPEND_GRACE_SECONDS=grace,
        _update_confirmation_summary=lambda *_a, **_kw: None,
    )
    # 绑定真实挂起实现（SimpleNamespace 不实现描述符协议，需显式传 self）
    agent._suspend_confirmation = lambda *a, **kw: FunctionCallAgent._suspend_confirmation(
        agent, *a, **kw
    )
    return agent


def _pending_confirmation():
    return SimpleNamespace(
        id="c-1",
        owner_account_id=uuid4(),
        status="pending",
        resume_context={"suspended": False, "thread_id": "", "user_query": ""},
    )


def _state_with_query(query: str = "帮我给客户发一封邮件"):
    return {
        "task_id": uuid4(),
        "messages": [HumanMessage(content=query)],
    }


class TestWaitForConfirmationSuspend:
    def test_suspend_when_enabled_and_still_pending(self, monkeypatch):
        confirmation = _pending_confirmation()
        _patch_wait_env(monkeypatch, confirmation, suspend_enabled=True)

        result = FunctionCallAgent._wait_for_confirmation(
            _wait_agent(),
            confirmation.id,
            account_id=confirmation.owner_account_id,
            timeout_seconds=0.05,
            poll_interval=0.01,
            state=_state_with_query(),
        )

        assert result == "suspend"
        assert confirmation.resume_context["suspended"] is True
        assert confirmation.resume_context["thread_id"] == "conv:abc"
        assert confirmation.resume_context["user_query"] == "帮我给客户发一封邮件"

    def test_timeout_unchanged_when_disabled(self, monkeypatch):
        confirmation = _pending_confirmation()
        _patch_wait_env(monkeypatch, confirmation, suspend_enabled=False)

        result = FunctionCallAgent._wait_for_confirmation(
            _wait_agent(),
            confirmation.id,
            account_id=confirmation.owner_account_id,
            timeout_seconds=0.05,
            poll_interval=0.01,
            state=_state_with_query(),
        )

        assert result == "timeout"
        # 未开启时不登记挂起：复活轨道保持惰性
        assert confirmation.resume_context["suspended"] is False

    def test_grace_shortens_blocking_window_when_enabled(self, monkeypatch):
        """挂起模式不等满 600s：宽限耗尽即挂起（释放 worker/流）。"""
        import time

        confirmation = _pending_confirmation()
        _patch_wait_env(monkeypatch, confirmation, suspend_enabled=True)

        started = time.monotonic()
        result = FunctionCallAgent._wait_for_confirmation(
            _wait_agent(grace=0.05),
            confirmation.id,
            account_id=confirmation.owner_account_id,
            poll_interval=0.01,
            state=_state_with_query(),
        )
        elapsed = time.monotonic() - started

        assert result == "suspend"
        assert elapsed < 5

    def test_returns_confirm_when_user_decides_before_mark(self, monkeypatch):
        """末次竞态：登记时发现已确认 → 返回 confirmed（就地执行，不得再挂起）。"""
        confirmation = _pending_confirmation()
        _patch_wait_env(monkeypatch, confirmation, suspend_enabled=True)
        monkeypatch.setattr(
            "internal.service.tool_confirmation_service.mark_confirmation_suspended",
            lambda *_a, **_kw: "confirmed",
        )

        result = FunctionCallAgent._wait_for_confirmation(
            _wait_agent(),
            confirmation.id,
            account_id=confirmation.owner_account_id,
            timeout_seconds=0.05,
            poll_interval=0.01,
            state=_state_with_query(),
        )

        assert result == "confirmed"

    def test_falls_back_to_timeout_when_mark_fails(self, monkeypatch):
        """登记失败（DB 异常等）→ 回退既有安全默认并记日志，不留悬空确认。"""
        confirmation = _pending_confirmation()
        _patch_wait_env(monkeypatch, confirmation, suspend_enabled=True)
        monkeypatch.setattr(
            "internal.service.tool_confirmation_service.mark_confirmation_suspended",
            lambda *_a, **_kw: "",
        )

        result = FunctionCallAgent._wait_for_confirmation(
            _wait_agent(),
            confirmation.id,
            account_id=confirmation.owner_account_id,
            timeout_seconds=0.05,
            poll_interval=0.01,
            state=_state_with_query(),
        )

        assert result == "timeout"

    def test_switch_defaults_to_off_when_reader_unavailable(self, monkeypatch):
        """开关读取异常视为关：保持既有语义不变。"""

        class _BoomService:
            def __init__(self):
                raise RuntimeError("db down")

        monkeypatch.setattr(
            "internal.service.approval_resume_service.ApprovalResumeService",
            _BoomService,
        )

        assert _confirmation_suspend_enabled() is False


class TestToolsAfterCondition:
    def test_ends_turn_when_suspended(self):
        assert FunctionCallAgent._tools_after_condition({"approval_suspended": True}) == END

    def test_continues_to_llm_otherwise(self):
        assert FunctionCallAgent._tools_after_condition({}) == "llm"
        assert (
            FunctionCallAgent._tools_after_condition({"approval_suspended": False})
            == "llm"
        )


class _FakeQueueManager:
    def __init__(self):
        self.published = []

    def publish(self, task_id, thought):
        self.published.append((task_id, thought))


class _FakeTool:
    name = "execute_code"

    def __init__(self):
        self.invocations = []

    def invoke(self, args):
        self.invocations.append(args)
        raise AssertionError("挂起路径不得执行工具")


def _build_config(tools):
    return AgentConfig.model_construct(
        user_id=uuid4(),
        invoke_from=InvokeFrom.WEB_APP,
        max_iteration_count=2,
        preset_prompt="preset",
        enable_long_term_memory=False,
        tools=tools,
        tool_policy=ToolPolicy(),
        review_config={
            "enable": False,
            "keywords": [],
            "inputs_config": {"enable": False, "preset_response": ""},
            "outputs_config": {"enable": False},
        },
    )


class TestToolsNodeSuspendBranch:
    def _run_suspend_branch(self, monkeypatch, decision: str = "suspend"):
        tool = _FakeTool()
        confirmation_id = str(uuid4())
        agent = FunctionCallAgent.model_construct(
            llm=SimpleNamespace(), agent_config=_build_config(tools=[tool])
        )
        agent._agent_queue_manager = _FakeQueueManager()
        progress_calls = []
        monkeypatch.setattr(
            agent,
            "_create_tool_confirmation",
            lambda *_a, **_kw: {"id": confirmation_id, "status": "pending"},
        )
        monkeypatch.setattr(agent, "_wait_for_confirmation", lambda *_a, **_kw: decision)
        monkeypatch.setattr(agent, "_update_confirmation_summary", lambda *_a, **_kw: None)
        # 显式声明前提：本用例验证「需要确认」的挂起分支，故关闭智能审批自动放行。
        # 不 mock 时会读真实 admin 治理策略（execute_code 已配 require_confirmation=false，
        # 用于沙箱免审批）→ 工具被自动放行、根本走不到确认分支，用例随部署配置静默误红。
        monkeypatch.setattr(
            agent, "_smart_approval_allows", staticmethod(lambda *_a, **_kw: False)
        )
        monkeypatch.setattr(
            agent,
            "_publish_tool_progress",
            lambda state, id_, tool_call, **kwargs: progress_calls.append(kwargs),
        )
        task_id = uuid4()
        state = {
            "task_id": task_id,
            "messages": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "call-1",
                            "name": "execute_code",
                            "args": {"code": "print(1)"},
                        },
                        {
                            "id": "call-2",
                            "name": "execute_code",
                            "args": {"code": "print(2)"},
                        },
                    ],
                )
            ],
        }
        result = agent._tools_node(state)
        return agent, tool, confirmation_id, progress_calls, result

    def test_suspend_closes_all_calls_and_ends_turn(self, monkeypatch):
        agent, tool, confirmation_id, progress_calls, result = self._run_suspend_branch(
            monkeypatch
        )

        # 1.本轮标记置位（条件边据此结束本轮）
        assert result["approval_suspended"] is True
        # 2.工具未被授权：确认前不得进入执行名单
        assert result["authorized_tools"] == []
        # 3.工具未执行
        assert tool.invocations == []
        # 4.全部未决 tool_calls 以 ToolMessage 闭合（不留下悬空 tool_calls）
        tool_messages = [m for m in result["messages"] if isinstance(m, ToolMessage)]
        assert [m.tool_call_id for m in tool_messages] == ["call-1", "call-2"]
        assert "尚未执行" in tool_messages[0].content
        assert "本轮已暂停" in tool_messages[1].content
        # 5.进度行：挂起（pending + reason=suspended），不再是 running
        assert progress_calls[-1]["reason"] == "suspended"
        # 6.事件流：确认卡保持 pending + 用户可见暂停说明 + AGENT_END 收尾
        events = [thought for _, thought in agent._agent_queue_manager.published]
        confirmation_events = [
            e for e in events if e.event == QueueEvent.TOOL_CONFIRMATION_REQUIRED
        ]
        assert confirmation_events
        assert confirmation_events[-1].confirmation_id == confirmation_id
        assert confirmation_events[-1].confirmation_status == "pending"
        message_events = [e for e in events if e.event == QueueEvent.AGENT_MESSAGE]
        assert message_events and "已暂停本轮执行" in message_events[-1].answer
        assert events[-1].event == QueueEvent.AGENT_END

    def test_normal_execution_still_returns_llm(self, monkeypatch):
        """非挂起路径不受影响：confirmed 决策仍执行工具并登记本轮授权。"""
        agent, tool, _confirmation_id, _progress, result = self._run_suspend_branch(
            monkeypatch, decision="confirmed"
        )

        assert result["approval_suspended"] is False
        assert len(tool.invocations) == 2
        assert len(result["authorized_tools"]) == 1
        assert result["authorized_tools"][0].startswith("execute_code@")
