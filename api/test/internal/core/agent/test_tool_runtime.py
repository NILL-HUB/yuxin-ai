"""ToolRuntime 单元测试（超时 / 取消 / 策略解析）。"""
from __future__ import annotations

import contextvars
import threading
import time

import pytest

from internal.core.agent import tool_runtime as runtime


class _Tool:
    name = "demo"

    def __init__(self, *, sleep_seconds: float = 0.0, result: str = "ok"):
        self.sleep_seconds = sleep_seconds
        self.result = result

    def invoke(self, _args):
        if self.sleep_seconds:
            time.sleep(self.sleep_seconds)
        return self.result


@pytest.fixture(autouse=True)
def _no_app_context(monkeypatch):
    # worker 线程里不初始化真实 app/DB，只验证执行/超时生命周期
    monkeypatch.setattr(
        "internal.lib.runtime_context.run_in_app_context", lambda fn: fn
    )


def test_resolve_policy_defaults_to_inline_timed():
    policy = runtime.resolve_tool_policy(_Tool())
    assert policy.execution_mode == "inline"
    assert policy.timeout_kind == "timed"
    assert policy.timeout_ms == runtime._DEFAULT_INLINE_TIMEOUT_MS


def test_resolve_policy_network_module_uses_worker():
    class _WebTool(_Tool):
        pass

    _WebTool.__module__ = "internal.core.tools.builtin_tools.providers.web_tools.web_extract"
    policy = runtime.resolve_tool_policy(_WebTool())
    assert policy.execution_mode == "worker"
    assert policy.timeout_ms == runtime._DEFAULT_WORKER_TIMEOUT_MS


def test_resolve_policy_long_task_has_no_timeout():
    tool = _Tool()
    tool.name = "render_video"
    policy = runtime.resolve_tool_policy(tool)
    assert policy.timeout_kind == "none"
    assert policy.uncertain_on_timeout is False


def test_resolve_policy_meta_tool_stays_inline():
    tool = _Tool()
    tool.name = "spawn_subagent"
    policy = runtime.resolve_tool_policy(tool)
    assert policy.execution_mode == "inline"


def test_worker_timeout_returns_without_waiting_for_slow_tool():
    tool = _Tool(sleep_seconds=1.0)
    tool.timeout_seconds = 0.15

    started = time.monotonic()
    with pytest.raises(runtime.ToolTimeoutError) as exc:
        runtime.invoke_tool(tool, {}, tool_name="demo", message_id="m1", tool_call_id="c1")
    elapsed = time.monotonic() - started

    assert elapsed < 0.6
    assert exc.value.uncertain is True
    assert "结果未知" in str(exc.value)


def test_cancel_bus_wakes_worker_before_deadline():
    tool = _Tool(sleep_seconds=1.0)
    tool.timeout_seconds = 5
    result: dict = {}

    def _run():
        try:
            runtime.invoke_tool(
                tool,
                {},
                tool_name="demo",
                message_id="m2",
                tool_call_id="c2",
            )
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc

    thread = threading.Thread(target=_run)
    thread.start()
    time.sleep(0.1)

    assert runtime.abort_tools_for_message("m2") == 1
    thread.join(timeout=2.0)

    assert thread.is_alive() is False
    assert isinstance(result.get("error"), runtime.ToolCancelledError)


def test_worker_preserves_parent_contextvars(monkeypatch):
    """worker 线程必须继承调用线程的 emitter/registrar 等 ContextVar。"""
    marker = contextvars.ContextVar("marker", default="")

    def _capture(fn):
        ctx = contextvars.copy_context()
        return lambda: ctx.run(fn)

    monkeypatch.setattr("internal.lib.runtime_context.run_in_app_context", _capture)

    class _ContextTool:
        name = "demo"

        def invoke(self, _args):
            return marker.get()

    token = marker.set("parent-value")
    try:
        tool = _ContextTool()
        tool.timeout_seconds = 2
        result = runtime.invoke_tool(tool, {}, tool_name="demo")
    finally:
        marker.reset(token)

    assert result == "parent-value"


def test_inline_timeout_marks_timeout_after_tool_returns():
    tool = _Tool(sleep_seconds=0.15)
    with pytest.raises(runtime.ToolTimeoutError):
        runtime.invoke_tool(
            tool,
            {},
            tool_name="demo",
            timeout_ms=30,
        )
