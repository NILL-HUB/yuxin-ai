"""会话「执行中」标记（单一权威）。

数据源：Redis `agent:conv-running:<conversation_id>`，TTL 600s 兜底。
写入/清除由 run 执行器统一调用（assistant 主链路与外部入口 run 化共用），
只用于 UI 徽标与「队列派发前会话是否空闲」判断，不是串行锁。
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

CONVERSATION_RUNNING_KEY_PREFIX = "agent:conv-running:"
CONVERSATION_RUNNING_TTL_SECONDS = 600


def _resolve_redis(redis_client: Optional[Any] = None):
    if redis_client is not None:
        return redis_client
    from app.http.module import injector
    from redis import Redis

    return injector.get(Redis)


def mark_conversation_running(
    conversation_id: str,
    *,
    redis_client: Optional[Any] = None,
    ttl: int = CONVERSATION_RUNNING_TTL_SECONDS,
) -> None:
    cid = str(conversation_id or "").strip()
    if not cid:
        return
    try:
        _resolve_redis(redis_client).setex(
            f"{CONVERSATION_RUNNING_KEY_PREFIX}{cid}", int(ttl), "1"
        )
    except Exception:
        logger.warning("标记会话执行中失败（不影响执行）", exc_info=True)


def unmark_conversation_running(
    conversation_id: str, *, redis_client: Optional[Any] = None
) -> None:
    cid = str(conversation_id or "").strip()
    if not cid:
        return
    try:
        _resolve_redis(redis_client).delete(f"{CONVERSATION_RUNNING_KEY_PREFIX}{cid}")
    except Exception:
        logger.warning("清除会话执行标记失败（靠 TTL 兜底）", exc_info=True)


def is_conversation_running(
    conversation_id: str, *, redis_client: Optional[Any] = None
) -> bool:
    cid = str(conversation_id or "").strip()
    if not cid:
        return False
    try:
        return bool(
            _resolve_redis(redis_client).exists(
                f"{CONVERSATION_RUNNING_KEY_PREFIX}{cid}"
            )
        )
    except Exception:
        logger.warning("查询会话执行标记失败（按空闲处理）", exc_info=True)
        return False
