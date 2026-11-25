"""工具执行指标（进程内，诊断用）。

用途：回答「哪个工具慢/超时/被停止/并发被拒」，而不是只靠日志翻找。
指标是进程内的（API / 每个 Celery worker 各自一份），不做持久化——工具执行
频次高、写库会放大负担；管理端诊断页读取当前 API 进程快照即可。

线程安全：所有读写走同一把锁；记录成本 O(1)。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any

_lock = threading.Lock()
_stats: dict[str, dict[str, Any]] = {}
_recent: deque[dict[str, Any]] = deque(maxlen=100)
_schedule: dict[str, Any] = {
    "batches": 0,
    "parallel_batches": 0,
    "parallel_rounds": 0,
    "conflict_batches": 0,
    "fallback_serial": 0,
}

_OUTCOMES = ("success", "error", "timeout", "cancelled", "concurrency_rejected")
_PROBLEM_OUTCOMES = {"error", "timeout", "cancelled", "concurrency_rejected"}
_SLOW_THRESHOLD_MS = 30_000


def record_tool_execution(
    tool_name: str,
    *,
    outcome: str,
    duration_ms: int,
    message: str = "",
    stack: str = "",
) -> None:
    name = str(tool_name or "").strip() or "unknown"
    kind = outcome if outcome in _OUTCOMES else "error"
    duration = max(0, int(duration_ms))
    now = time.time()
    with _lock:
        stat = _stats.get(name)
        if stat is None:
            stat = {
                "tool": name,
                "calls": 0,
                **{key: 0 for key in _OUTCOMES},
                "total_ms": 0,
                "max_ms": 0,
                "last_called_at": 0.0,
                "last_problem": "",
            }
            _stats[name] = stat
        stat["calls"] += 1
        stat[kind] += 1
        stat["total_ms"] += duration
        stat["max_ms"] = max(int(stat["max_ms"]), duration)
        stat["last_called_at"] = now
        if kind in _PROBLEM_OUTCOMES or duration >= _SLOW_THRESHOLD_MS:
            summary = message or kind
            stat["last_problem"] = f"{kind}: {summary}"[:300]
            _recent.appendleft(
                {
                    "at": now,
                    "tool": name,
                    "outcome": kind,
                    "duration_ms": duration,
                    "message": str(message or "")[:500],
                    "stack": str(stack or "")[:4000],
                }
            )


def record_schedule_batch(
    *,
    batch_size: int,
    parallel: bool,
    rounds: int = 0,
    conflicts: bool = False,
) -> None:
    """记录批内调度分布（并行批/串行回退/同资源冲突）。"""
    with _lock:
        _schedule["batches"] += 1
        if parallel:
            _schedule["parallel_batches"] += 1
            _schedule["parallel_rounds"] += max(1, int(rounds))
            if conflicts:
                _schedule["conflict_batches"] += 1
        else:
            _schedule["fallback_serial"] += 1


def tool_metrics_snapshot(*, limit: int = 50) -> dict[str, Any]:
    """返回指标快照：按调用量排序的工具表 + 最近问题事件。"""
    with _lock:
        tools = []
        for stat in _stats.values():
            calls = max(1, int(stat["calls"]))
            tools.append(
                {
                    **stat,
                    "avg_ms": int(stat["total_ms"] / calls),
                }
            )
        tools.sort(key=lambda item: item["calls"], reverse=True)
        return {
            "tools": tools[: max(1, int(limit))],
            "recent": list(_recent),
            "schedule": dict(_schedule),
        }


def reset_tool_metrics() -> None:
    """测试/排障用：清空进程内指标。"""
    with _lock:
        _stats.clear()
        _recent.clear()
        for key in _schedule:
            _schedule[key] = 0
