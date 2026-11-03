"""编排类副作用持久队列（Effect）。

定位（2026-11-03）：
- 只承载「决策之后要做的外部动作」：回复、启动、投递；
- 不替代 Celery：Celery 负责调度 dispatcher，Effect 负责幂等、保序、退避、重启恢复；
- 模型工具调用仍在 Agent 循环内同步执行，不进入本队列。
"""
from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    UUID,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Effect(Base):
    __tablename__ = "effect"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_effect_id"),
        UniqueConstraint("kind", "dedupe_key", name="uq_effect_kind_dedupe"),
        Index("effect_status_due_idx", "status", "due_at"),
        Index("effect_order_created_idx", "order_key", "created_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    # reply / launch / deliver
    kind = Column(String(64), nullable=False)
    dedupe_key = Column(String(255), nullable=False)
    payload = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # pending / running / succeeded / failed / dropped
    status = Column(String(16), nullable=False, server_default=text("'pending'::character varying"))
    attempts = Column(Integer, nullable=False, server_default=text("0"))
    max_attempts = Column(Integer, nullable=False, server_default=text("5"))
    due_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))
    order_key = Column(String(128), nullable=False, server_default=text("''::character varying"))
    last_error = Column(Text, nullable=False, server_default=text("''::text"))
    created_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    completed_at = Column(DateTime, nullable=True)
