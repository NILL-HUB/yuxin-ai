"""对话记忆召回的运行时统计（Redis 共享 + 进程内兜底），供 /memory/health 与排障。

为什么需要：预算/超时/空召回此前只有日志，无法在健康检查里回答
「最近召回是否长期降级为空」。本模块只记录**结果级**事实：
意图、耗时、是否超预算、是否注入到内容；不做采样决策、不写库。

存储：**以 Redis 为权威**（LPUSH + LTRIM + EXPIRE / INCR）。历史实现只有进程内
deque，而召回实际发生在 Celery worker 进程、`/memory/health` 在 API 进程读取——
跨进程不共享，API 侧恒为 samples=0（2026-11-26 用户反馈「记忆召回健康始终没有
数据」的根因；叠加 API 重启即归零）。Redis 不可用时退回进程内环形缓冲，保证
采集逻辑永不抛错、不影响对话主链路。
"""

from __future__ import annotations

import json
import threading
from collections import deque
from typing import Deque, Dict, List

_MAX_SAMPLES = 200
_lock = threading.Lock()
_samples: Deque[Dict[str, object]] = deque(maxlen=_MAX_SAMPLES)
# rerank 静默降级计数：重排失败时结果退回原顺序，**用户侧不可见但记忆质量下降**。
# 此前只有 error 日志，无法在 /memory/health 上监控。
_rerank_degraded = 0
# 「召回实际等待时长」样本（2026-11-14）：召回是**早启动、晚 join** 的，用户真正
# 多等的只是 `handle.result(budget)` 的耗时。这个值 ≈0 说明召回已被上游
# （指挥官决策等 LLM 调用）完全掩盖——用它回答「召回延迟用户能不能感觉到」。
_wait_samples: Deque[Dict[str, object]] = deque(maxlen=_MAX_SAMPLES)

# ---- Redis 共享存储（跨 Celery / API 进程） ----
_KEY_RECALL = "memory:recall:stats:v1"
_KEY_WAIT = "memory:recall:wait:v1"
_KEY_RERANK = "memory:recall:rerank:v1"
_TTL_SECONDS = 86400


def _redis():
    """返回 Redis 客户端；未初始化或连接不可用时返回 None。"""
    try:
        from internal.extension.redis_extension import redis_client

        return redis_client
    except Exception:
        return None


def _append_shared(
    key: str, payload: Dict[str, object], fallback: Deque[Dict[str, object]]
) -> None:
    client = _redis()
    if client is not None:
        try:
            client.lpush(key, json.dumps(payload, ensure_ascii=False))
            client.ltrim(key, 0, _MAX_SAMPLES - 1)
            client.expire(key, _TTL_SECONDS)
            return
        except Exception:
            # 连接失败静默退回进程内，不影响对话主链路
            pass
    with _lock:
        fallback.append(payload)


def _load_shared(key: str, fallback: Deque[Dict[str, object]]) -> List[Dict[str, object]]:
    client = _redis()
    if client is not None:
        try:
            raw = client.lrange(key, 0, -1) or []
        except Exception:
            raw = None
        if raw is not None:
            items: List[Dict[str, object]] = []
            for entry in raw:
                try:
                    items.append(json.loads(entry))
                except Exception:
                    continue
            return items
    with _lock:
        return list(fallback)


def _incr_shared(key: str) -> int:
    client = _redis()
    if client is not None:
        try:
            value = client.incr(key)
            client.expire(key, _TTL_SECONDS)
            return int(value)
        except Exception:
            pass
    global _rerank_degraded
    with _lock:
        _rerank_degraded += 1
        return _rerank_degraded


def _get_shared_count(key: str) -> int:
    client = _redis()
    if client is not None:
        try:
            return int(client.get(key) or 0)
        except Exception:
            pass
    with _lock:
        return _rerank_degraded


def record_recall(
    *,
    intent: str,
    duration_ms: float,
    timed_out: bool,
    has_text: bool,
) -> None:
    """记录一次对话召回（成功/超时/空结果都记）。"""
    _append_shared(
        _KEY_RECALL,
        {
            "intent": str(intent or "unknown"),
            "duration_ms": max(float(duration_ms or 0.0), 0.0),
            "timed_out": bool(timed_out),
            "has_text": bool(has_text),
        },
        _samples,
    )


def record_rerank_degraded() -> None:
    """记录一次 rerank 静默降级（fail-open 退回原顺序）。"""
    _incr_shared(_KEY_RERANK)


def rerank_degraded_count() -> int:
    """rerank 降级累计次数（Redis 权威，跨进程）。"""
    return _get_shared_count(_KEY_RERANK)


def record_recall_wait(
    *, recall_wait_ms: float, budget_s: float | None, deep_recall: bool = False
) -> None:
    """记录一次召回的**实际等待**时长（`result()` 耗时，不是检索总耗时）。"""
    _append_shared(
        _KEY_WAIT,
        {
            "wait_ms": max(float(recall_wait_ms or 0.0), 0.0),
            "budget_s": float(budget_s or 0.0),
            "deep": bool(deep_recall),
        },
        _wait_samples,
    )


def wait_snapshot() -> Dict[str, object]:
    """召回等待快照：回答「召回延迟是否被上游掩盖」。

    - ``hidden_ratio``：wait < 100ms 的占比。召回早启动、晚 join，若 join 时
      已经跑完，用户额外等待≈0 → 该比例高说明**召回延迟用户感知不到**；
    - ``exhausted_ratio``：wait 达到预算 95% 以上的占比（说明被预算截断，
      此时召回质量可能不完整）；
    - ``deep_recall_count``：深回忆请求数（用户显式要求翻记忆的次数）。
    """
    items = _load_shared(_KEY_WAIT, _wait_samples)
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
    """测试用：清零计数（同时清 Redis）。"""
    global _rerank_degraded
    with _lock:
        _rerank_degraded = 0
    client = _redis()
    if client is not None:
        try:
            client.delete(_KEY_RERANK)
        except Exception:
            pass


def _percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(len(ordered) * p)) - 1))
    return round(ordered[index], 1)


def snapshot() -> Dict[str, object]:
    """最近召回快照：p50/p95、超预算率、空注入率 + 分意图计数。"""
    items = _load_shared(_KEY_RECALL, _samples)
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
