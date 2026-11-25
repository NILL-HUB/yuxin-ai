"""统一子进程执行器：进程组 + 超时杀树 + 输出上限 + 工具停止联动。

背景：``subprocess.run(timeout=...)`` 只杀直接子进程；shell 脚本/构建工具 fork 出的
后代会在超时后继续存活（残留进程、锁文件、端口占用）。本模块统一：

1. POSIX 用 ``start_new_session`` 建独立进程组，超时/停止时 ``killpg`` 整组；
   Windows 用 ``taskkill /F /T`` 杀整棵进程树；
2. 执行期间把「杀树」注册为 ToolRuntime 的 abort 回调：用户点停止时立即终止，
   而不是等工具自觉检查取消标记；
3. 超时抛 ``CommandTimeout``（``subprocess.TimeoutExpired`` 子类，既有捕获不变）；
4. 输出按字符上限截断，避免大日志撑爆内存/上下文。

新代码执行外部命令应走这里，不要再直接 ``subprocess.run``。
"""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from typing import Any, Sequence

DEFAULT_MAX_OUTPUT_CHARS = 400_000
_KILL_WAIT_SECONDS = 5.0

_IS_WINDOWS = os.name == "nt"


class CommandTimeout(subprocess.TimeoutExpired):
    """超时且已强杀整棵进程树；保留 TimeoutExpired 的 output/stderr。"""


class CommandResult:
    """轻量命令结果（字段与 ``subprocess.CompletedProcess`` 对齐）。"""

    __slots__ = ("args", "returncode", "stdout", "stderr")

    def __init__(self, args: Sequence[str], returncode: int, stdout: str, stderr: str):
        self.args = list(args)
        self.returncode = int(returncode)
        self.stdout = stdout
        self.stderr = stderr

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return f"CommandResult(returncode={self.returncode}, args={self.args!r})"


def kill_process_tree(process: subprocess.Popen, *, wait: float = _KILL_WAIT_SECONDS) -> None:
    """终止进程及其全部后代；进程已退出时不做任何事。"""
    if process.poll() is not None:
        return
    if _IS_WINDOWS:
        with contextlib.suppress(Exception):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                check=False,
            )
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    with contextlib.suppress(Exception):
        process.kill()
    with contextlib.suppress(Exception):
        process.wait(timeout=max(0.1, wait))


def _truncate(text: str | None, limit: int) -> str:
    value = text or ""
    if limit <= 0 or len(value) <= limit:
        return value
    return f"{value[:limit]}\n…（输出已截断，原长 {len(value)} 字符）"


def run_command(
    command: Sequence[str],
    *,
    timeout: float | None = None,
    cwd: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    check: bool = False,
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
) -> CommandResult:
    """执行命令并等待结束；超时/停止时整组杀树。

    - ``timeout=None`` 表示不设预算（长任务），但仍可被用户停止中断；
    - 非零退出码只在 ``check=True`` 时抛 ``CalledProcessError``；
    - 被用户停止时抛 ToolRuntime 的 ``ToolCancelledError``（调用方无需自己判断）。
    """
    from internal.core.agent.tool_runtime import (
        ToolCancelledError,
        current_tool_name,
        is_tool_cancelled,
        register_tool_cancel_handler,
        unregister_tool_cancel_handler,
    )

    cmd = [str(part) for part in command]
    process = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=not _IS_WINDOWS,
    )
    aborted = threading.Event()

    def _abort() -> None:
        aborted.set()
        kill_process_tree(process)

    register_tool_cancel_handler(_abort)
    try:
        try:
            stdout, stderr = process.communicate(input=input_text, timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_process_tree(process)
            with contextlib.suppress(Exception):
                stdout, stderr = process.communicate(timeout=_KILL_WAIT_SECONDS)
            raise CommandTimeout(cmd, timeout, output=stdout, stderr=stderr) from None
    finally:
        unregister_tool_cancel_handler(_abort)

    if aborted.is_set() or is_tool_cancelled():
        raise ToolCancelledError(current_tool_name() or cmd[0])

    result = CommandResult(
        cmd,
        process.returncode if process.returncode is not None else -1,
        _truncate(stdout, max_output_chars),
        _truncate(stderr, max_output_chars),
    )
    if check and result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode,
            cmd,
            output=result.stdout,
            stderr=result.stderr,
        )
    return result
