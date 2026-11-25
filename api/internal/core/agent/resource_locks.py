"""进程级资源锁：同一副作用资源（文件/entry/kb/设备/浏览器…）串行。

批内调度已经把同资源的写操作分到不同轮；本模块覆盖**跨 Agent 波次**：
multi-agent 的多个子任务在同一进程的线程池里并行执行，若同时写同一文件/同一设备，
仅靠批内分轮无法发现。这里按 ``scope_key`` 加进程级锁，等待过程可被取消令牌打断。

只锁写操作；只读调用不进入。锁按 key 惰性创建，refcount 归零即回收，避免长期累积。
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

_WAIT_POLL_SECONDS = 0.2
DEFAULT_WAIT_TIMEOUT_SECONDS = 120.0


class ResourceBusyError(RuntimeError):
    """同一资源长时间被占用：本次未执行（不是结果未知）。"""

    def __init__(self, scope_key: str):
        self.scope_key = str(scope_key or "")
        self.uncertain = False
        super().__init__(
            f"资源 {self.scope_key} 正被其他任务占用，本次未执行；请稍后重试。"
        )


class _Entry:
    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.refs = 0


_entries: dict[str, _Entry] = {}
_guard = threading.Lock()


def _retain(scope_key: str) -> _Entry:
    with _guard:
        entry = _entries.get(scope_key)
        if entry is None:
            entry = _Entry()
            _entries[scope_key] = entry
        entry.refs += 1
        return entry


def _release(scope_key: str, entry: _Entry) -> None:
    with _guard:
        entry.refs -= 1
        if entry.refs <= 0 and _entries.get(scope_key) is entry:
            _entries.pop(scope_key, None)


def _is_cancelled(cancel_token: Any) -> bool:
    if cancel_token is None:
        return False
    try:
        return bool(cancel_token.is_cancelled())
    except Exception:  # noqa: BLE001 - 令牌实现异常不影响加锁
        return False


@contextmanager
def resource_scope(
    scope_key: str,
    *,
    tool_name: str = "",
    cancel_token: Any = None,
    timeout_seconds: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """按资源键获取进程级锁；空 key 直接放行。"""
    key = str(scope_key or "").strip()
    if not key:
        yield
        return

    entry = _retain(key)
    acquired = False
    try:
        deadline = time.monotonic() + max(1.0, float(timeout_seconds))
        while True:
            if entry.lock.acquire(timeout=_WAIT_POLL_SECONDS):
                acquired = True
                break
            if _is_cancelled(cancel_token):
                from internal.core.agent.tool_runtime import ToolCancelledError

                raise ToolCancelledError(tool_name, "等待资源锁时被取消")
            if time.monotonic() >= deadline:
                raise ResourceBusyError(key)
        yield
    finally:
        if acquired:
            entry.lock.release()
        _release(key, entry)


def active_scope_keys() -> list[str]:
    """当前持有/等待中的资源键（诊断用）。"""
    with _guard:
        return sorted(_entries.keys())
