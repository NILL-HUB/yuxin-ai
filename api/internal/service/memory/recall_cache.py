"""记忆召回纯函数中间结果缓存（Redis 跨请求，2026-12-19）。

为什么需要
----------
2026-12-19 1000 条基准把 DeepSeek 查询理解、rerank、embedding 单次成本暴露出来：
跨语言/追问每次召回都重新调 DeepSeek（3.5–6.3s）、每次 re-embed（均值 0.46s，尾延迟
最高 7.7s）、每次 rerank（约 0.87s）。这些步骤都是「相同输入 → 相同输出」的纯函数，
同一问题重复提问/重试/多入口重放时没有理由从零再算一遍。

缓存什么 / 不缓存什么
--------------------
- **缓存**：查询理解（翻译/指代消解/改写）与 rerank 整批分数；
  二者只依赖输入文本与模型/提示词版本，键中自带模型身份与提示词/文档哈希，
  模型或提示词变更自然失配；Redis 不可用/异常一律 fail-open 回落原始计算。
  rerank 用「一个 query 一条记录」而非每候选一条键（300 候选会写 300 个 Redis key，
  内存膨胀）；候选文档任一变化则整批失配重排（正常重复查询命中）。
  查询向量缓存复用既有权威入口 ``EmbeddingsService.embed_query_cached``（模型作用域 +
  Redis 缓存），不在本模块重复实现第二套向量缓存。
- **不缓存**：最终记忆文本/召回结果。记忆随时可能被用户编辑/删除/合并/权限变化，
  缓存最终文本需要复杂失效链，一次漏失效就会召回已删除记忆（违反软删/隐私约束）。
  每次仍执行真实检索/机密切分，只消除重复的模型/重排开销。
- 键只放输入哈希与 owner 主体段（供治理按主体清理），不落原始查询/历史明文；
  value 仅缓存结果文本/分数，TTL 7 天兜底。
"""

from __future__ import annotations

import base64
import hashlib
import logging
import math
import struct
from typing import Any, Optional

from internal.config.memory_settings import settings

logger = logging.getLogger(__name__)

_CACHE_VERSION = "v1"


def _redis():
    """当前 Flask app 的 Redis 客户端；无 app 上下文/未初始化返回 None（fail-open）。"""
    try:
        from internal.context import current_app

        return current_app.extensions.get("redis")
    except Exception:
        return None


def _cfg():
    return getattr(settings, "recall_cache", None)


def enabled() -> bool:
    cfg = _cfg()
    return bool(cfg is not None and getattr(cfg, "enabled", True))


def _ttl(field: str) -> int:
    cfg = _cfg()
    value = getattr(cfg, field, 0) if cfg is not None else 0
    try:
        return max(0, int(value or 0))
    except Exception:
        return 0


def _digest(*parts: Any) -> str:
    h = hashlib.sha256()
    for part in parts:
        raw = part if isinstance(part, bytes) else str(part if part is not None else "").encode("utf-8")
        h.update(len(raw).to_bytes(4, "big"))
        h.update(raw)
    return h.hexdigest()


def _key(kind: str, *parts: Any) -> str:
    cfg = _cfg()
    prefix = str(getattr(cfg, "key_prefix", "memory:recall_cache:") or "memory:recall_cache:")
    return f"{prefix}{_CACHE_VERSION}:{kind}:{_digest(*parts)}"


def _scoped_key(kind: str, scope: str, *parts: Any) -> str:
    """含 owner 主体的键：主体作为冒号分隔段保留，供 GDPR/治理按 ``*:{owner}:*`` 清理。"""
    cfg = _cfg()
    prefix = str(getattr(cfg, "key_prefix", "memory:recall_cache:") or "memory:recall_cache:")
    return f"{prefix}{_CACHE_VERSION}:{kind}:{scope}:{_digest(*parts)}"


def _text(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    if isinstance(raw, bytes):
        try:
            return raw.decode("utf-8")
        except Exception:
            return None
    return str(raw)


# ---------------------------------------------------------------------------
# 查询理解（翻译 / 指代消解 / 改写）
# ---------------------------------------------------------------------------
def get_query_understanding(
    scope: str, tag: str, model_signature: str, prompt: str, original: str
) -> Optional[str]:
    if not enabled() or not model_signature or not str(scope or "").strip():
        return None
    redis = _redis()
    if redis is None:
        return None
    try:
        return _text(redis.get(_scoped_key("qu", str(scope).strip(), tag, model_signature, prompt, original)))
    except Exception:
        logger.debug("recall_cache: query understanding get failed", exc_info=True)
        return None


def set_query_understanding(
    scope: str, tag: str, model_signature: str, prompt: str, original: str, value: str
) -> None:
    ttl = _ttl("query_understanding_ttl_seconds")
    if not enabled() or not model_signature or not value or ttl <= 0 or not str(scope or "").strip():
        return
    redis = _redis()
    if redis is None:
        return
    try:
        redis.setex(
            _scoped_key("qu", str(scope).strip(), tag, model_signature, prompt, original),
            ttl,
            str(value),
        )
    except Exception:
        logger.debug("recall_cache: query understanding set failed", exc_info=True)


def purge_owner(scope: str) -> int:
    """清理某主体的查询理解缓存（账户/记忆治理时调用；失败 fail-open）。"""
    owner = str(scope or "").strip()
    if not owner:
        return 0
    redis = _redis()
    if redis is None:
        return 0
    try:
        cfg = _cfg()
        prefix = str(getattr(cfg, "key_prefix", "memory:recall_cache:") or "memory:recall_cache:")
        keys = list(redis.scan_iter(match=f"{prefix}{_CACHE_VERSION}:*:{owner}:*"))
        if keys:
            redis.delete(*keys)
        return len(keys)
    except Exception:
        logger.debug("recall_cache: purge_owner failed", exc_info=True)
        return 0


# ---------------------------------------------------------------------------
# rerank 整批分数（owner 作用域，一个 query 一条记录）
# ---------------------------------------------------------------------------
def _rerank_cache_key(
    scope: str, model_signature: str, query: str, documents: list[str]
) -> str:
    return _scoped_key("rerank", scope, model_signature, query, *documents)


def _pack_scores(scores: list[float]) -> bytes:
    values = [float(x) for x in scores]
    return base64.b64encode(struct.pack(f"<{len(values)}f", *values))


def _unpack_scores(raw: Any, expected: int) -> Optional[list[float]]:
    try:
        text = _text(raw)
        if expected <= 0 or not text:
            return None
        data = base64.b64decode(text.encode("ascii"))
        if len(data) != expected * 4:
            return None
        values = list(struct.unpack(f"<{expected}f", data))
        if not all(math.isfinite(v) for v in values):
            return None
        return values
    except Exception:
        return None


def get_rerank_scores(
    scope: str, model_signature: str, query: str, documents: list[str]
) -> Optional[list[float]]:
    """返回与 ``documents`` 对齐的缓存分数列表；未命中/Redis 异常返回 None。"""
    if (
        not enabled()
        or not model_signature
        or not str(scope or "").strip()
        or not documents
    ):
        return None
    redis = _redis()
    if redis is None:
        return None
    try:
        raw = redis.get(
            _rerank_cache_key(str(scope).strip(), model_signature, query, documents)
        )
        return _unpack_scores(raw, len(documents)) if raw is not None else None
    except Exception:
        logger.debug("recall_cache: rerank get failed", exc_info=True)
        return None


def set_rerank_scores(
    scope: str,
    model_signature: str,
    query: str,
    documents: list[str],
    scores: list[float],
) -> None:
    ttl = _ttl("rerank_ttl_seconds")
    if (
        not enabled()
        or not model_signature
        or not str(scope or "").strip()
        or ttl <= 0
        or not documents
        or len(scores) != len(documents)
    ):
        return
    redis = _redis()
    if redis is None:
        return
    try:
        redis.setex(
            _rerank_cache_key(str(scope).strip(), model_signature, query, documents),
            ttl,
            _pack_scores(scores),
        )
    except Exception:
        logger.debug("recall_cache: rerank set failed", exc_info=True)


__all__ = [
    "enabled",
    "get_query_understanding",
    "set_query_understanding",
    "purge_owner",
    "get_rerank_scores",
    "set_rerank_scores",
]
