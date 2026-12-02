"""记忆**写入与派发**的运行时统计（Redis 共享），供 /memory/health 与管理端观测。

## 为什么需要（2026-12-02 排障经历）

排查「并发 10 条对话只写入 5 条」时，整条链路上**零可观测数据**：

| 环节 | 当时能看到的 | 后果 |
|---|---|---|
| 派发 | 无（`logger.info` 被 root WARNING 过滤） | 无法区分「没调用」与「调用失败」 |
| 任务执行 | 无 | 无法确认 worker 是否收到 |
| 写入结果 | 只能事后查 DB | 无法关联「哪一轮丢了」 |

结果在「Celery 丢单」「代码没部署」两个错误假设上各耗了一轮。

本模块只记录**结果级**事实（不采样、不写库、不阻塞主链路）：
- 派发次数与失败数（`dispatched` / `dispatch_failed`）
- 任务执行终态（`written` / `diary` / `skipped` / `failed`）
- 分类改写次数（Agent 指定类别被检测器覆盖）
- 跳过原因分布（`ai_response_empty` / `engine_disabled` / `agent_curated` / ...）

## 存储

与 `recall_stats.py` 同构：**Redis 为权威**（跨 Celery worker / API 进程），
进程内 deque 兜底（Redis 不可用时仍能出数据）。键 TTL 24h，按 UTC 日期分桶，
保留最近 N 天——`/memory/health` 读当日与昨日即可回答「今天有没有丢」。
"""

from __future__ import annotations

import json
import threading
from collections import deque
from datetime import UTC, datetime
from typing import Deque, Dict, List

_MAX_SAMPLES = 300
_lock = threading.Lock()

# 进程内兜底（Redis 不可用时使用）
_events: Deque[Dict[str, object]] = deque(maxlen=_MAX_SAMPLES)

# ---- Redis 共享键（按 UTC 日期分桶） ----
_KEY_EVENTS_PREFIX = "memory:write:events:v1:"
_KEY_COUNTERS_PREFIX = "memory:write:counters:v1:"
_TTL_SECONDS = 2 * 86400  # 保留 2 天（今日 + 昨日对照）


def _redis():
    try:
        from internal.extension.redis_extension import redis_client

        return redis_client
    except Exception:
        return None


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def record_event(
    stage: str,
    *,
    outcome: str,
    query: str = "",
    conversation_id: str = "",
    detail: str = "",
) -> None:
    """记录一次写入链路事件（派发 / 执行 / 跳过）。

    Args:
        stage: 环节——``dispatch``（派发）/ ``execute``（任务执行）/ ``skip``（主动跳过）
        outcome: 结果——``dispatched``/``dispatch_failed``/``written``/``diary``/
            ``failed``/``agent_curated``/``ai_response_empty``/``engine_disabled``
        query: 用户原话（截断到 24 字，用于把「哪一轮丢了」对上号）
        conversation_id: 会话 id（截断到 8 位）
        detail: 附加说明（如分类改写 `identity→health`）

    **绝不抛错**：观测是增强项，任何异常都不能影响记忆写入主链路。
    """
    try:
        payload = {
            "stage": str(stage or "")[:16],
            "outcome": str(outcome or "")[:24],
            "query": str(query or "")[:24],
            "conv": str(conversation_id or "")[:8],
            "detail": str(detail or "")[:40],
            "at": datetime.now(UTC).isoformat(),
        }
        redis_client = _redis()
        if redis_client is None:
            with _lock:
                _events.append(payload)
            return
        day = _today()
        pipe = redis_client.pipeline()
        pipe.lpush(_KEY_EVENTS_PREFIX + day, json.dumps(payload, ensure_ascii=False))
        pipe.ltrim(_KEY_EVENTS_PREFIX + day, 0, _MAX_SAMPLES - 1)
        pipe.expire(_KEY_EVENTS_PREFIX + day, _TTL_SECONDS)
        # 计数器：stage:outcome → 次数
        pipe.hincrby(_KEY_COUNTERS_PREFIX + day, f"{payload['stage']}:{payload['outcome']}", 1)
        pipe.expire(_KEY_COUNTERS_PREFIX + day, _TTL_SECONDS)
        pipe.execute()
    except Exception:
        # 观测失败绝不影响写入
        pass


def record_classification_override(
    requested: str, resolved: str, *, query: str = "", conversation_id: str = ""
) -> None:
    """记录「Agent 指定类别被检测器改写」（`memory_add` 路径）。

    这是排查「为什么这条记忆变成另一类」的关键事实——历史实现只写 DB
    metadata，看不到改写频次；改写率异常升高通常意味着 Agent 的分类判断在漂移。
    """
    record_event(
        "classify",
        outcome="overridden",
        query=query,
        conversation_id=conversation_id,
        detail=f"{requested}→{resolved}",
    )


def snapshot(day: str | None = None) -> Dict[str, object]:
    """返回当日（或指定日期）写入链路快照：计数器 + 最近事件。

    Returns:
        ``{"date": "YYYY-MM-DD", "counters": {...}, "recent": [...], "total_events": N}``
    """
    try:
        target = str(day or _today())
        redis_client = _redis()
        if redis_client is None:
            with _lock:
                recent = list(_events)[-_MAX_SAMPLES:]
            counters: Dict[str, int] = {}
            for item in recent:
                key = f"{item.get('stage')}:{item.get('outcome')}"
                counters[key] = counters.get(key, 0) + 1
            return {
                "date": target,
                "counters": counters,
                "recent": recent[::-1][:20],
                "total_events": len(recent),
                "source": "process_memory",
            }

        raw_counters = redis_client.hgetall(_KEY_COUNTERS_PREFIX + target) or {}
        counters = {
            (k.decode("utf-8") if isinstance(k, bytes) else str(k)): int(v)
            for k, v in raw_counters.items()
        }
        raw_events = redis_client.lrange(_KEY_EVENTS_PREFIX + target, 0, 19) or []
        recent: List[Dict[str, object]] = []
        for item in raw_events:
            try:
                recent.append(json.loads(item.decode("utf-8") if isinstance(item, bytes) else item))
            except Exception:
                continue
        return {
            "date": target,
            "counters": counters,
            "recent": recent,
            "total_events": sum(counters.values()),
            "source": "redis",
        }
    except Exception:
        return {"date": str(day or _today()), "counters": {}, "recent": [], "total_events": 0}


def delivery_health() -> Dict[str, object]:
    """写入投递的健康判定（供 `/memory/health` 的 overall 参考）。

    判据（同日对照）：
    - ``dispatched`` 与 ``written+diary`` 的差值 = **在途/丢失**；
    - 差值 > 已派发数的 20% 且总数 ≥ 5 → `degraded`（可能 worker 积压或丢单）；
    - ``dispatch_failed`` > 0 → `degraded`；
    - 当日无任何事件 → `unknown`（新部署或 Redis 不可用）。
    """
    today = snapshot()
    counters = today.get("counters") or {}
    dispatched = int(counters.get("dispatch:dispatched", 0))
    failed = int(counters.get("dispatch:dispatch_failed", 0))
    executed = int(counters.get("execute:written", 0)) + int(counters.get("execute:diary", 0))
    skipped = sum(
        v for k, v in counters.items() if k.startswith("skip:") or k.startswith("execute:skip")
    )
    total = dispatched + failed
    if total == 0:
        return {"status": "unknown", "dispatched": 0, "executed": 0, "note": "当日无写入事件"}
    pending = max(dispatched - executed - skipped, 0)
    status = "healthy"
    if failed > 0:
        status = "degraded"
    elif dispatched >= 5 and pending > dispatched * 0.2:
        status = "degraded"
    return {
        "status": status,
        "dispatched": dispatched,
        "dispatch_failed": failed,
        "executed": executed,
        "skipped": skipped,
        "pending": pending,
    }
