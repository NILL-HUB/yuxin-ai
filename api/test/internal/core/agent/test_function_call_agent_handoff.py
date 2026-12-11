"""浏览器 handoff 的 Agent 侧编排（2026-12-12）。

handoff 复用既有 tool_confirmation 等待框架：工具返回
``agent_directive.kind=handoff`` → Agent 创建确认卡并阻塞等待 →
用户点「继续」→ confirmed → 模型收到「先 snapshot」提示继续同一轮。

这里只测编排契约（不启动 LLM/DB）：
- 创建确认时 reason 带用户可读说明；
- confirmed 后返回「先 snapshot」且标记完成；
- 取消/超时返回可读终态且不标记完成。
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from internal.core.agent.agents.function_call_agent import FunctionCallAgent


def _agent(monkeypatch, decision: str, *, created=None):
    agent = FunctionCallAgent.__new__(FunctionCallAgent)
    agent._agent_queue_manager = SimpleNamespace(
        publish=lambda *args, **kwargs: None
    )

    def fake_create(state, tool_call, tool_policy, *, reason=None, **kwargs):
        if created is not None:
            created["reason"] = reason
        return {"id": "cf-1", "risk_level": "medium"}

    monkeypatch.setattr(agent, "_create_tool_confirmation", fake_create)
    monkeypatch.setattr(
        agent,
        "_wait_for_confirmation",
        lambda confirmation_id, **kwargs: decision,
    )
    return agent


def _call(agent):
    return agent._handle_browser_handoff(
        state={"task_id": str(uuid4())},
        tool_call={
            "id": str(uuid4()),
            "name": "browser_action",
            "args": {"action": "click", "selector": "#submit"},
        },
        tool_policy=SimpleNamespace(),
        public_tool_result={
            "ok": False,
            "error_code": "captcha_blocked",
            "handoff": {
                "message": "页面需要人机验证：请完成验证后继续",
                "session_id": "conv-1",
            },
        },
        account_id="acct-1",
        tool_call_id=str(uuid4()),
        latency=0.1,
    )


def test_confirmed_handoff_creates_confirmation_and_returns_snapshot_hint(monkeypatch):
    created = {}
    agent = _agent(monkeypatch, "confirmed", created=created)

    serialized, completed = _call(agent)

    assert completed is True
    assert "验证" in created["reason"]
    assert "snapshot" in serialized
    assert "handoff_completed" in serialized


def test_cancelled_handoff_does_not_continue(monkeypatch):
    agent = _agent(monkeypatch, "cancelled")

    serialized, completed = _call(agent)

    assert completed is False
    assert "handoff_cancelled" in serialized
    assert "取消" in serialized


def test_timeout_handoff_is_readable(monkeypatch):
    agent = _agent(monkeypatch, "timeout")

    serialized, completed = _call(agent)

    assert completed is False
    assert "handoff_cancelled" in serialized


def test_confirmation_unavailable_keeps_original_result(monkeypatch):
    agent = FunctionCallAgent.__new__(FunctionCallAgent)
    agent._agent_queue_manager = SimpleNamespace(
        publish=lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        agent,
        "_create_tool_confirmation",
        lambda state, tool_call, tool_policy, **kwargs: None,
    )

    serialized, completed = _call(agent)

    assert completed is False
    assert "captcha_blocked" in serialized
