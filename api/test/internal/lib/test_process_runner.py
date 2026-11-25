"""统一子进程执行器：超时杀树、停止联动、输出截断。"""
from __future__ import annotations

import contextvars
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from internal.core.agent import tool_runtime as runtime
from internal.lib import process_runner


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_run_command_success():
    result = process_runner.run_command(_py("print('ok')"), timeout=10)

    assert result.returncode == 0
    assert result.stdout.strip() == "ok"


def test_run_command_check_raises_called_process_error():
    with pytest.raises(subprocess.CalledProcessError) as exc:
        process_runner.run_command(_py("import sys; sys.exit(3)"), timeout=10, check=True)

    assert exc.value.returncode == 3


def test_run_command_timeout_kills_process_tree(tmp_path: Path):
    """超时后整组被杀：子进程醒来不会继续写文件。"""
    marker = tmp_path / "late.txt"
    code = (
        "import time, pathlib\n"
        "time.sleep(1.5)\n"
        f"pathlib.Path({str(marker)!r}).write_text('alive')\n"
    )
    started = time.monotonic()
    with pytest.raises(process_runner.CommandTimeout):
        process_runner.run_command(_py(code), timeout=0.3)
    elapsed = time.monotonic() - started

    assert elapsed < 2.5  # taskkill /T 在 Windows 上有秒级开销
    time.sleep(1.6)
    assert marker.exists() is False


def test_run_command_truncates_output():
    result = process_runner.run_command(
        _py("print('x' * 200)"), timeout=10, max_output_chars=50
    )

    assert len(result.stdout) < 120
    assert "输出已截断" in result.stdout


def test_run_command_aborts_with_tool_cancel(monkeypatch, tmp_path: Path):
    """用户停止：子进程被杀，调用方收到 ToolCancelledError，而不是等命令自然结束。"""
    marker = tmp_path / "cancelled.txt"
    code = (
        "import time, pathlib\n"
        "time.sleep(1.5)\n"
        f"pathlib.Path({str(marker)!r}).write_text('alive')\n"
    )
    started = threading.Event()
    result: dict = {}

    def _capture(fn):
        ctx = contextvars.copy_context()
        return lambda: ctx.run(fn)

    monkeypatch.setattr("internal.lib.runtime_context.run_in_app_context", _capture)

    class _RunCommandTool:
        name = "demo"
        timeout_seconds = 30

        def invoke(self, _args):
            started.set()
            return process_runner.run_command(_py(code), timeout=None)

    def _run():
        try:
            runtime.invoke_tool(_RunCommandTool(), {}, tool_name="demo", message_id="proc-m1")
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc

    thread = threading.Thread(target=_run)
    thread.start()
    assert started.wait(2.0) is True

    assert runtime.abort_tools_for_message("proc-m1") == 1
    thread.join(timeout=3.0)

    assert isinstance(result.get("error"), runtime.ToolCancelledError)
    time.sleep(1.6)
    assert marker.exists() is False
