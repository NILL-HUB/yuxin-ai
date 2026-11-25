"""工具调用重试与循环守卫的回归护栏。

设计约束（2026-11-02）：
- 只对「瞬时错误 + 幂等调用」自动重试；点击/输入/发布等副作用调用绝不自动重试。
- 同一动作签名重复超过上限时，只停用该动作，不结束整个任务。
"""

from __future__ import annotations

import pytest

from internal.core.agent.agents import function_call_agent as fca
from internal.core.agent.agents.function_call_agent import FunctionCallAgent
from internal.core.agent.failure_policy import (
    MAX_REPEATED_ACTIONS,
    MAX_REPEATED_IDEMPOTENT_ACTIONS,
)


class _Tool:
    name = "browser_action"

    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    def invoke(self, args):
        index = min(self.calls, len(self.results) - 1)
        item = self.results[index]
        self.calls += 1
        if isinstance(item, Exception):
            raise item
        return item


class _CancelToken:
    def __init__(self, cancelled: bool = False):
        self.cancelled = cancelled

    def is_cancelled(self) -> bool:
        return self.cancelled


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(fca, "sleep_before_retry", lambda *a, **k: 0)


def test_transient_error_retried_for_idempotent_tool():
    tool = _Tool([ConnectionResetError("Connection reset by peer"), {"ok": True, "title": "ok"}])
    tool_call = {"name": "browser_action", "args": {"action": "snapshot"}}

    result = FunctionCallAgent._invoke_tool_with_retry(tool, tool_call)

    assert result["ok"] is True
    assert tool.calls == 2


def test_non_idempotent_tool_is_not_retried():
    tool = _Tool([ConnectionResetError("Connection reset by peer")])
    tool_call = {"name": "browser_action", "args": {"action": "click", "selector": "#login"}}

    with pytest.raises(ConnectionResetError):
        FunctionCallAgent._invoke_tool_with_retry(tool, tool_call)

    assert tool.calls == 1


def test_permanent_error_is_not_retried():
    tool = _Tool([RuntimeError("invalid selector: target not found")])
    tool_call = {"name": "browser_action", "args": {"action": "snapshot"}}

    with pytest.raises(RuntimeError):
        FunctionCallAgent._invoke_tool_with_retry(tool, tool_call)

    assert tool.calls == 1


def test_transient_tool_payload_is_retried():
    tool = _Tool(
        [
            {"ok": False, "error": "Timeout 30000ms exceeded"},
            {"ok": True, "title": "ok"},
        ]
    )
    tool_call = {"name": "browser_action", "args": {"action": "navigate", "url": "https://a.b"}}

    result = FunctionCallAgent._invoke_tool_with_retry(tool, tool_call)

    assert result["ok"] is True
    assert tool.calls == 2


def test_cancelled_token_prevents_retry():
    tool = _Tool([ConnectionResetError("Connection reset by peer")])
    tool_call = {"name": "browser_action", "args": {"action": "snapshot"}}

    # 已取消的调用不再进入 handler（对齐 ZCode executeWithTimeout：abort 先于执行）
    from internal.core.agent.tool_runtime import ToolCancelledError

    with pytest.raises(ToolCancelledError):
        FunctionCallAgent._invoke_tool_with_retry(
            tool, tool_call, cancel_token=_CancelToken(cancelled=True)
        )

    assert tool.calls == 0


def test_action_guard_blocks_repeated_signature_only():
    counts: dict[str, int] = {}
    blocked: dict[str, str] = {}
    args = {"action": "click", "selector": "#login"}

    outcomes = [
        FunctionCallAgent._evaluate_action_guard(counts, blocked, "browser_action", args)[0]
        for _ in range(MAX_REPEATED_ACTIONS + 1)
    ]

    assert outcomes[:MAX_REPEATED_ACTIONS] == [""] * MAX_REPEATED_ACTIONS
    assert outcomes[-1] == "repeated_action"

    # 换一个动作签名不受影响（验证码/重复只作用于同一动作）
    other = FunctionCallAgent._evaluate_action_guard(
        counts, blocked, "browser_action", {"action": "navigate", "url": "https://x.y"}
    )
    assert other[0] == ""


def test_action_guard_blocks_tool_after_directive():
    counts: dict[str, int] = {}
    blocked = {"browser_action": "captcha"}

    reason, _, blocked_reason = FunctionCallAgent._evaluate_action_guard(
        counts, blocked, "browser_action", {"action": "navigate", "url": "https://x.y"}
    )

    assert reason == "tool_blocked"
    assert blocked_reason == "captcha"


def test_idempotent_calls_allow_more_repeats_for_polling():
    """只读调用可能被用作轮询：阈值比点击类动作更宽，避免误伤正常轮询。"""
    counts: dict[str, int] = {}
    blocked: dict[str, str] = {}
    args = {"action": "snapshot"}

    outcomes = [
        FunctionCallAgent._evaluate_action_guard(
            counts, blocked, "browser_action", args
        )[0]
        for _ in range(MAX_REPEATED_IDEMPOTENT_ACTIONS + 1)
    ]

    assert outcomes[:MAX_REPEATED_IDEMPOTENT_ACTIONS] == [""] * MAX_REPEATED_IDEMPOTENT_ACTIONS
    assert outcomes[-1] == "repeated_action"


def test_polling_calls_are_not_treated_as_runaway_loop():
    """os_terminal 用 task_id 轮询后台任务可以重复，不能被守卫拦截。"""
    counts: dict[str, int] = {}
    blocked: dict[str, str] = {}
    args = {"task_id": "bg-1"}

    outcomes = [
        FunctionCallAgent._evaluate_action_guard(
            counts, blocked, "os_terminal", args
        )[0]
        for _ in range(10)
    ]

    assert outcomes == [""] * 10

    # 普通终端执行（无 task_id）仍然受重复守卫保护
    command_args = {"command": "ls"}
    outcomes2 = [
        FunctionCallAgent._evaluate_action_guard(
            counts, blocked, "os_terminal", command_args
        )[0]
        for _ in range(MAX_REPEATED_ACTIONS + 1)
    ]
    assert outcomes2[-1] == "repeated_action"


def test_mcp_readonly_annotation_allows_retry():
    class _ReadOnly:
        metadata = {"annotations": {"readOnlyHint": True}}

    class _Destructive:
        metadata = {"annotations": {"destructiveHint": True, "idempotentHint": True}}

    class _Parallel:
        metadata = {"parallel_safe": True}

    class _Plain:
        metadata = {"annotations": {"openWorldHint": True}}

    assert FunctionCallAgent._is_idempotent_tool(_ReadOnly(), "mcp_search", {}) is True
    assert FunctionCallAgent._is_idempotent_tool(_Destructive(), "mcp_delete", {}) is False
    assert FunctionCallAgent._is_idempotent_tool(_Parallel(), "mcp_list", {}) is True
    assert FunctionCallAgent._is_idempotent_tool(_Plain(), "mcp_mutate", {}) is False
