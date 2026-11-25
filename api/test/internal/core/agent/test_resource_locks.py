"""进程级资源锁：同资源串行、不同资源并行、取消可打断等待。"""
from __future__ import annotations

import threading
import time

import pytest

from internal.core.agent import resource_locks
from internal.core.agent.tool_runtime import ToolCancelledError


class _Token:
    def __init__(self, cancelled: bool = False):
        self.cancelled = cancelled

    def is_cancelled(self) -> bool:
        return self.cancelled


def test_same_scope_serializes():
    intervals: list[tuple[float, float]] = []
    guard = threading.Lock()

    def _run():
        with resource_locks.resource_scope("file:/tmp/a.txt"):
            started = time.perf_counter()
            time.sleep(0.15)
            with guard:
                intervals.append((started, time.perf_counter()))

    threads = [threading.Thread(target=_run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    first, second = sorted(intervals)
    assert first[1] <= second[0] + 0.02
    assert resource_locks.active_scope_keys() == []


def test_different_scopes_run_in_parallel():
    barrier = threading.Barrier(2, timeout=2)

    def _run(key: str):
        with resource_locks.resource_scope(key):
            barrier.wait()

    threads = [
        threading.Thread(target=_run, args=("file:/tmp/a.txt",)),
        threading.Thread(target=_run, args=("file:/tmp/b.txt",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    assert all(not thread.is_alive() for thread in threads)
    assert resource_locks.active_scope_keys() == []


def test_cancel_token_breaks_lock_wait():
    released = threading.Event()

    def _hold():
        with resource_locks.resource_scope("device:dev-1"):
            released.wait(2.0)

    holder = threading.Thread(target=_hold)
    holder.start()
    # 等 holder 真正拿到锁
    deadline = time.monotonic() + 1.0
    while not resource_locks.active_scope_keys() and time.monotonic() < deadline:
        time.sleep(0.01)

    started = time.monotonic()
    with pytest.raises(ToolCancelledError):
        with resource_locks.resource_scope(
            "device:dev-1",
            tool_name="os_terminal",
            cancel_token=_Token(cancelled=True),
        ):
            pass
    elapsed = time.monotonic() - started

    released.set()
    holder.join(timeout=2)
    assert elapsed < 1.0


def test_empty_scope_is_noop():
    with resource_locks.resource_scope(""):
        pass
    assert resource_locks.active_scope_keys() == []
