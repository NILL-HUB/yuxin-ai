"""对话记忆召回的运行时统计（进程内环形缓冲，供 /memory/health 与排障）。

为什么需要：预算/超时/空召回此前只有日志，无法在健康检查里回答
「最近召回是否长期降级为空」。本模块只记录**结果级**事实：
意图、耗时、是否超预算、是否注入到内容；不做采样决策、不写库。

多 worker 下每个进程各有一份快照（health 返回的是当前进程视角），
用于发现趋势已足够；跨进程聚合交给 Prometheus 指标。
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Deque, Dict, List

_MAX_SAMPLES = 200
_lock = threading.Lock()
_samples: Deque[Dict[str, object]] = deque(maxlen=_MAX_SAMPLES)
# rerank 静默降级计数（进程级累计）：重排失败时结果退回原顺序，**用户侧不可见
# 但记忆质量下降**。此前只有 error 日志，无法在 /memory/health 上监控。
_rerank_degraded = 0


def record_recall(
    *,
    intent: str,
    duration_ms: float,
    timed_out: bool,
    has_text: bool,
) -> None:
    """记录一次对话召回（成功/超时/空结果都记）。"""
    with _lock:
        _samples.append(
            {
                "intent": str(intent or "unknown"),
                "duration_ms": max(float(duration_ms or 0.0), 0.0),
                "timed_out": bool(timed_out),
                "has_text": bool(has_text),
            }
        )


def record_rerank_degraded() -> None:
    """记录一次 rerank 静默降级（fail-open 退回原顺序）。"""
    global _rerank_degraded
    with _lock:
        _rerank_degraded += 1


def rerank_degraded_count() -> int:
    """进程级累计的 rerank 降级次数。"""
    with _lock:
        return _rerank_degraded


def reset_rerank_degraded() -> None:
    """测试用：清零计数。"""
    global _rerank_degraded
    with _lock:
        _rerank_degraded = 0


def _percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(len(ordered) * p)) - 1))
    return round(ordered[index], 1)


def snapshot() -> Dict[str, object]:
    """最近召回快照：p50/p95、超预算率、空注入率 + 分意图计数。"""
    with _lock:
        items = list(_samples)
    if not items:
        return {
            "samples": 0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "timeout_rate": 0.0,
            "empty_rate": 0.0,
            "by_intent": {},
            "rerank_degraded": rerank_degraded_count(),
        }
    durations = [float(item["duration_ms"]) for item in items]
    timeouts = sum(1 for item in items if item["timed_out"])
    empties = sum(1 for item in items if not item["has_text"])
    by_intent: Dict[str, int] = {}
    for item in items:
        key = str(item["intent"])
        by_intent[key] = by_intent.get(key, 0) + 1
    return {
        "samples": len(items),
        "p50_ms": _percentile(durations, 0.5),
        "p95_ms": _percentile(durations, 0.95),
        "timeout_rate": round(timeouts / len(items), 3),
        "empty_rate": round(empties / len(items), 3),
        "by_intent": by_intent,
        "rerank_degraded": rerank_degraded_count(),
    }
