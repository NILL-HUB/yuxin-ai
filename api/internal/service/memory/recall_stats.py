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
# 「召回实际等待时长」样本（2026-11-14）：召回是**早启动、晚 join**的，用户真正
# 多等的只是 `handle.result(budget)` 的耗时。这个值 ≈0 说明召回已被上游
# （指挥官决策等 LLM 调用）完全掩盖——用它回答「召回延迟用户能不能感觉到」。
_wait_samples: Deque[Dict[str, object]] = deque(maxlen=_MAX_SAMPLES)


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


def record_recall_wait(
    *, recall_wait_ms: float, budget_s: float | None, deep_recall: bool = False
) -> None:
    """记录一次召回的**实际等待**时长（`result()` 耗时，不是检索总耗时）。"""
    with _lock:
        _wait_samples.append(
            {
                "wait_ms": max(float(recall_wait_ms or 0.0), 0.0),
                "budget_s": float(budget_s or 0.0),
                "deep": bool(deep_recall),
            }
        )


def wait_snapshot() -> Dict[str, object]:
    """召回等待快照：回答「召回延迟是否被上游掩盖」。

    - ``hidden_ratio``：wait < 100ms 的占比。召回早启动、晚 join，若 join 时
      已经跑完，用户额外等待≈0 → 该比例高说明**召回延迟用户感知不到**；
    - ``exhausted_ratio``：wait 达到预算 95% 以上的占比（说明被预算截断，
      此时召回质量可能不完整）；
    - ``deep_recall_count``：深回忆请求数（用户显式要求翻记忆的次数）。
    """
    with _lock:
        items = list(_wait_samples)
    if not items:
        return {
            "samples": 0,
            "wait_p50_ms": 0.0,
            "wait_p95_ms": 0.0,
            "hidden_ratio": 0.0,
            "exhausted_ratio": 0.0,
            "deep_recall_count": 0,
        }
    waits = [float(x["wait_ms"]) for x in items]
    hidden = sum(1 for w in waits if w < 100.0)
    exhausted = 0
    for x in items:
        budget_ms = float(x["budget_s"] or 0.0) * 1000.0
        if budget_ms > 0 and float(x["wait_ms"]) >= budget_ms * 0.95:
            exhausted += 1
    return {
        "samples": len(items),
        "wait_p50_ms": _percentile(waits, 0.5),
        "wait_p95_ms": _percentile(waits, 0.95),
        "hidden_ratio": round(hidden / len(items), 3),
        "exhausted_ratio": round(exhausted / len(items), 3),
        "deep_recall_count": sum(1 for x in items if x["deep"]),
    }


def reset_rerank_degraded() -> None:
    """测试用：清零计数。"""
    global _rerank_degraded
    with _lock:
        _rerank_degraded = 0
# 「召回实际等待时长」样本（2026-11-14）：召回是**早启动、晚 join**的，用户真正
# 多等的只是 `handle.result(budget)` 的耗时。这个值 ≈0 说明召回已被上游
# （指挥官决策等 LLM 调用）完全掩盖——用它回答「召回延迟用户能不能感觉到」。
_wait_samples: Deque[Dict[str, object]] = deque(maxlen=_MAX_SAMPLES)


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
