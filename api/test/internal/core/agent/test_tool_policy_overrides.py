"""工具执行契约覆盖：admin 配置 → ToolRuntime 解析。"""
from __future__ import annotations

import pytest

from internal.core.agent import tool_policy_overrides, tool_runtime


@pytest.fixture(autouse=True)
def _reset_cache():
    tool_policy_overrides.invalidate_tool_policy_overrides()
    yield
    tool_policy_overrides.invalidate_tool_policy_overrides()


def test_overrides_are_cached_and_invalidated(monkeypatch):
    calls = {"count": 0}

    def _load():
        calls["count"] += 1
        return (
            {"demo": {"timeout_kind": "timed", "timeout_ms": 5000, "max_concurrency": 2}},
            {},
        )

    monkeypatch.setattr(tool_policy_overrides, "_load_from_db", _load)

    first = tool_policy_overrides.get_tool_policy_overrides("demo")
    second = tool_policy_overrides.get_tool_policy_overrides("demo")

    assert first == second
    assert first["timeout_ms"] == 5000
    assert calls["count"] == 1

    tool_policy_overrides.invalidate_tool_policy_overrides()
    tool_policy_overrides.get_tool_policy_overrides("demo")
    assert calls["count"] == 2


def test_override_lookup_falls_back_to_tool_id(monkeypatch):
    monkeypatch.setattr(
        tool_policy_overrides,
        "_load_from_db",
        lambda: ({}, {"demo": {"execution_mode": "worker"}}),
    )

    assert tool_policy_overrides.get_tool_policy_overrides("demo") == {
        "execution_mode": "worker"
    }
    assert tool_policy_overrides.get_tool_policy_overrides("missing") is None


def test_resolve_policy_applies_admin_contract(monkeypatch):
    monkeypatch.setattr(
        tool_policy_overrides,
        "_load_from_db",
        lambda: (
            {
                "demo": {
                    "execution_mode": "worker",
                    "timeout_kind": "timed",
                    "timeout_ms": 8_000,
                    "cancellation_supported": False,
                    "max_concurrency": 3,
                }
            },
            {},
        ),
    )

    class _Demo:
        name = "demo"

    policy = tool_runtime.resolve_tool_policy(_Demo())

    assert policy.execution_mode == "worker"
    assert policy.timeout_ms == 8_000
    assert policy.cancellation_supported is False
    assert policy.max_concurrency == 3


def test_resolve_policy_ignores_invalid_or_out_of_range_override(monkeypatch):
    monkeypatch.setattr(
        tool_policy_overrides,
        "_load_from_db",
        lambda: (
            {
                "demo": {
                    "execution_mode": "magic",
                    "timeout_kind": "sometimes",
                    "timeout_ms": 1,
                    "max_concurrency": 999,
                }
            },
            {},
        ),
    )

    class _Demo:
        name = "demo"

    policy = tool_runtime.resolve_tool_policy(_Demo())

    assert policy.execution_mode == "inline"
    assert policy.timeout_kind == "timed"
    assert policy.timeout_ms == 100  # 夹到下限
    assert policy.max_concurrency == 64  # 夹到上限


def test_max_concurrency_rejects_parallel_call(monkeypatch):
    """并发闸门：同工具达到上限时第二次调用直接返回未执行。"""
    import contextvars
    import threading
    import time

    monkeypatch.setattr(
        tool_policy_overrides,
        "_load_from_db",
        lambda: ({"demo": {"max_concurrency": 1}}, {}),
    )

    def _capture(fn):
        ctx = contextvars.copy_context()
        return lambda: ctx.run(fn)

    monkeypatch.setattr("internal.lib.runtime_context.run_in_app_context", _capture)

    started = threading.Event()

    class _SlowTool:
        name = "demo"
        timeout_seconds = 5

        def invoke(self, _args):
            started.set()
            time.sleep(0.6)
            return "ok"

    errors: list[Exception] = []

    def _run():
        try:
            tool_runtime.invoke_tool(_SlowTool(), {}, tool_name="demo", message_id="conc-1")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=_run)
    thread.start()
    assert started.wait(2.0) is True

    with pytest.raises(tool_runtime.ToolConcurrencyError):
        tool_runtime.invoke_tool(_SlowTool(), {}, tool_name="demo", message_id="conc-2")

    thread.join(timeout=5)
    assert errors == []

    # 首个调用结束后释放槽位，可再次执行
    result = tool_runtime.invoke_tool(_SlowTool(), {}, tool_name="demo", message_id="conc-3")
    assert result == "ok"
