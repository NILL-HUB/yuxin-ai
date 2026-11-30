"""工具执行契约覆盖：admin 工具治理 → ToolRuntime。

`tool_governance_policy` 的执行契约字段（execution_mode / timeout_kind / timeout_ms /
cancellation_supported / max_concurrency）是**管理员可编辑**的唯一来源；字段为 NULL
表示沿用 ToolRuntime 的默认推断（不要求一次性给全部工具填值）。

读取侧 30s 进程内缓存：每次工具调用都查库不可接受；admin 保存后调用
``invalidate_tool_policy_overrides()`` 让本进程立即生效，其它进程（Celery worker）
最迟 30s 后自然刷新。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 30.0

_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "by_name": {}, "by_id": {}}


def _serialize_overrides(row: Any) -> dict[str, Any]:
    return {
        "execution_mode": row.execution_mode or None,
        "timeout_kind": row.timeout_kind or None,
        "timeout_ms": int(row.timeout_ms) if row.timeout_ms is not None else None,
        "cancellation_supported": row.cancellation_supported,
        "max_concurrency": int(row.max_concurrency) if row.max_concurrency is not None else None,
    }


def _load_from_db() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    from internal.extension.database_extension import db
    from internal.model.tool_governance_entity import ToolGovernancePolicy

    try:
        query = db.session.query(ToolGovernancePolicy).filter(
            (ToolGovernancePolicy.execution_mode.isnot(None))
            | (ToolGovernancePolicy.timeout_kind.isnot(None))
            | (ToolGovernancePolicy.timeout_ms.isnot(None))
            | (ToolGovernancePolicy.cancellation_supported.isnot(None))
            | (ToolGovernancePolicy.max_concurrency.isnot(None))
        )
        by_name: dict[str, dict[str, Any]] = {}
        by_id: dict[str, dict[str, Any]] = {}
        for row in query.all():
            entry = _serialize_overrides(row)
            if any(value is not None for value in entry.values()):
                by_id[str(row.tool_id)] = entry
                name = str(row.tool_name or "").strip()
                if name:
                    by_name[name] = entry
        return by_name, by_id
    finally:
        # 读路径必须收尾隐式事务（SQLAlchemy autobegin：SELECT 即 BEGIN）。
        # 不收尾则连接停在 `idle in transaction`，生产实测（2026-11-30）：
        # 3 个连接悬在此查询上最长 82 分钟，与 global_control_config 同源。
        # 有 pending 写时不动事务（可能被会话流程中间调用），交给调用方。
        _end_read_transaction()


def _end_read_transaction() -> None:
    """纯读场景结束隐式事务；有未提交写时不动（避免回滚别人的业务写）。"""
    from internal.extension.database_extension import db

    session = getattr(db, "session", None)
    rollback = getattr(session, "rollback", None)
    if not callable(rollback):
        return
    try:
        has_pending_writes = any(
            bool(getattr(session, attr, None))
            for attr in ("new", "dirty", "deleted")
        )
    except Exception:
        return
    if has_pending_writes:
        return
    try:
        rollback()
    except Exception:
        logger.debug("结束工具契约读事务失败（忽略）", exc_info=True)


def get_tool_policy_overrides(tool_name: str) -> dict[str, Any] | None:
    """按工具名读取执行契约覆盖；无覆盖/读取失败返回 None（沿用默认策略）。"""
    name = str(tool_name or "").strip()
    if not name:
        return None
    now = time.monotonic()
    with _lock:
        if now - float(_cache["at"]) < CACHE_TTL_SECONDS:
            entry = _cache["by_name"].get(name) or _cache["by_id"].get(name)
            return dict(entry) if entry else None
        try:
            by_name, by_id = _load_from_db()
        except Exception:  # noqa: BLE001 - 无 DB/上下文时保持默认策略，不阻断工具执行
            logger.debug("工具执行契约读取失败，沿用默认策略", exc_info=True)
            by_name, by_id = {}, {}
        _cache["at"] = now
        _cache["by_name"] = by_name
        _cache["by_id"] = by_id
        entry = by_name.get(name) or by_id.get(name)
        return dict(entry) if entry else None


def invalidate_tool_policy_overrides() -> None:
    """admin 保存后调用：本进程下一次解析立即重新读库。"""
    with _lock:
        _cache["at"] = 0.0
        _cache["by_name"] = {}
        _cache["by_id"] = {}
