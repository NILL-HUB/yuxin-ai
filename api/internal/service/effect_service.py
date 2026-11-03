"""编排类副作用队列（EffectService）。

只处理「决策之后要做的外部动作」：
- ``deliver``：把审批提醒投递到 WS/推送/短信；
- ``launch``：派发定时任务执行。

去重键保证同一动作只入队一次；同一 order_key 保序；失败指数退避；dispatcher
启动时把超时的 running 重置为 pending，避免进程崩溃后卡死。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, ClassVar, Optional

from injector import inject

from internal.model import Effect
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUS_DROPPED = "dropped"
TERMINAL_STATUSES = (STATUS_SUCCEEDED, STATUS_FAILED, STATUS_DROPPED)

KIND_DELIVER = "deliver"
KIND_LAUNCH = "launch"
EFFECT_KINDS = (KIND_DELIVER, KIND_LAUNCH)

_RETRY_BASE_SECONDS = 2
_RETRY_MAX_SECONDS = 300
_RUNNING_STALE_SECONDS = 600
_DEFAULT_RETENTION_DAYS = 30


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class EffectResult:
    status: str
    error: str = ""


@inject
@dataclass
class EffectService(BaseService):
    db: SQLAlchemy

    _handlers: ClassVar[dict[str, Callable[[dict], Any]]] = {}

    def __post_init__(self) -> None:
        from .effect_handlers import ensure_default_handlers

        ensure_default_handlers()

    # ------------------------------------------------------------------
    # 注册 / 入队
    # ------------------------------------------------------------------
    @classmethod
    def register_handler(cls, kind: str, handler: Callable[[dict], Any]) -> None:
        if kind not in EFFECT_KINDS:
            raise ValueError(f"不支持的 effect kind: {kind}")
        cls._handlers[kind] = handler

    def enqueue(
        self,
        kind: str,
        dedupe_key: str,
        payload: Optional[dict] = None,
        *,
        order_key: str = "",
        due_at: Optional[datetime] = None,
        max_attempts: int = 5,
    ) -> Effect:
        if kind not in EFFECT_KINDS:
            raise ValueError(f"不支持的 effect kind: {kind}")
        key = str(dedupe_key or "").strip()
        if not key:
            raise ValueError("effect dedupe_key 不能为空")
        existing = (
            self.db.session.query(Effect)
            .filter(Effect.kind == kind, Effect.dedupe_key == key)
            .first()
        )
        if existing is not None:
            if existing.status in (STATUS_PENDING, STATUS_RUNNING):
                self.update(
                    existing,
                    payload=payload or {},
                    order_key=order_key or existing.order_key,
                    due_at=due_at or existing.due_at,
                )
            return existing
        return self.create(
            Effect,
            kind=kind,
            dedupe_key=key,
            payload=payload or {},
            status=STATUS_PENDING,
            attempts=0,
            max_attempts=max(1, int(max_attempts)),
            due_at=due_at or _utcnow_naive(),
            order_key=order_key or "",
        )

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------
    def recover_running(self, stale_seconds: int = _RUNNING_STALE_SECONDS) -> int:
        cutoff = _utcnow_naive() - timedelta(seconds=max(30, int(stale_seconds)))
        rows = (
            self.db.session.query(Effect)
            .filter(Effect.status == STATUS_RUNNING, Effect.updated_at < cutoff)
            .all()
        )
        for row in rows:
            self.update(row, status=STATUS_PENDING, last_error="dispatcher 重启，重新排队")
        return len(rows)

    def dispatch_due(self, limit: int = 50) -> dict:
        """执行到期 effect；返回统计。"""
        recovered = self.recover_running()
        now = _utcnow_naive()
        rows = (
            self.db.session.query(Effect)
            .filter(Effect.status == STATUS_PENDING, Effect.due_at <= now)
            .order_by(Effect.order_key.asc(), Effect.created_at.asc())
            .limit(max(1, min(int(limit), 200)))
            .with_for_update(skip_locked=True)
            .all()
        )
        handled = 0
        failed = 0
        skipped = 0
        claimed: list[Effect] = []
        seen_order: set[str] = set()
        for row in rows:
            order_key = str(row.order_key or "")
            if order_key and order_key in seen_order:
                skipped += 1
                continue
            if order_key:
                earlier = (
                    self.db.session.query(Effect.id)
                    .filter(
                        Effect.order_key == order_key,
                        Effect.status.in_((STATUS_PENDING, STATUS_RUNNING)),
                        Effect.created_at < row.created_at,
                    )
                    .first()
                )
                if earlier is not None:
                    skipped += 1
                    continue
                seen_order.add(order_key)
            with self.db.auto_commit():
                row.status = STATUS_RUNNING
                row.attempts = int(row.attempts or 0) + 1
                row.updated_at = _utcnow_naive()
            claimed.append(row)

        for row in claimed:
            handler = self._handlers.get(str(row.kind or ""))
            if handler is None:
                self._finish(row, STATUS_FAILED, f"未注册 handler: {row.kind}")
                failed += 1
                continue
            try:
                result = handler(dict(row.payload or {}))
                if isinstance(result, EffectResult):
                    status, error = result.status, result.error
                elif isinstance(result, tuple) and len(result) == 2:
                    status, error = str(result[0]), str(result[1])
                else:
                    status, error = STATUS_SUCCEEDED, ""
            except Exception as exc:
                logger.warning("effect 执行失败 id=%s kind=%s", row.id, row.kind, exc_info=True)
                status, error = STATUS_PENDING, str(exc or "执行失败")
            if status == STATUS_PENDING:
                if int(row.attempts or 0) >= int(row.max_attempts or 5):
                    self._finish(row, STATUS_FAILED, error or "超过最大重试次数")
                    failed += 1
                else:
                    backoff = min(_RETRY_BASE_SECONDS ** max(int(row.attempts or 1), 1), _RETRY_MAX_SECONDS)
                    self.update(
                        row,
                        status=STATUS_PENDING,
                        due_at=_utcnow_naive() + timedelta(seconds=backoff),
                        last_error=(error or "")[:4000],
                    )
                    skipped += 1
            else:
                self._finish(row, status, error)
                handled += 1
        purged = self.cleanup()
        return {"recovered": recovered, "handled": handled, "failed": failed, "skipped": skipped, "purged": purged}

    def _finish(self, row: Effect, status: str, error: str = "") -> None:
        self.update(
            row,
            status=status,
            last_error=(error or "")[:4000],
            completed_at=_utcnow_naive() if status in TERMINAL_STATUSES else None,
        )

    def cleanup(self, retention_days: int = _DEFAULT_RETENTION_DAYS, limit: int = 200) -> int:
        cutoff = _utcnow_naive() - timedelta(days=max(1, int(retention_days)))
        rows = (
            self.db.session.query(Effect)
            .filter(Effect.status.in_(TERMINAL_STATUSES), Effect.updated_at < cutoff)
            .order_by(Effect.updated_at.asc())
            .limit(max(1, int(limit)))
            .all()
        )
        for row in rows:
            self.delete(row)
        return len(rows)
