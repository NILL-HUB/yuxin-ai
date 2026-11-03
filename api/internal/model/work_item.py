"""工作项（WorkItem）：持久化生命周期投影。

定位（2026-11-03）：
- 把 chat_run / schedule_run / task_session / tool_confirmation 四套执行记录
  统一到一张「需要人处理 / 可恢复 / 已结束」的生命周期视图；
- **不替代执行器**：底层记录仍是执行明细，WorkItem 只记录状态、授权、恢复入口；
- 状态转移只允许走 ``WorkItemService.transition``，并追加 ``work_item_event``。
"""
from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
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


class WorkItem(Base):
    __tablename__ = "work_item"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_work_item_id"),
        UniqueConstraint("kind", "ref_id", name="uq_work_item_kind_ref"),
        Index(
            "work_item_owner_state_updated_idx",
            "owner_account_id",
            "state",
            "updated_at",
        ),
        Index(
            "work_item_owner_state_priority_idx",
            "owner_account_id",
            "state",
            "priority",
            "updated_at",
        ),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    owner_account_id = Column(
        UUID, ForeignKey("account.id", name="fk_work_item_owner_account_id_account"), nullable=False
    )
    # chat_run / schedule_run / task_session / tool_confirmation / proactive_action
    kind = Column(String(32), nullable=False)
    # 对应执行记录 id；同一 kind + ref_id 只允许一个工作项
    ref_id = Column(String(64), nullable=False, server_default=text("''::character varying"))
    parent_work_item_id = Column(UUID, nullable=True)
    conversation_id = Column(UUID, nullable=True)
    message_id = Column(UUID, nullable=True)
    title = Column(String(255), nullable=False, server_default=text("''::character varying"))
    summary = Column(Text, nullable=False, server_default=text("''::text"))
    # queued / running / idle / waiting_person / review / blocked / failed / done / cancelled
    state = Column(String(32), nullable=False, server_default=text("'queued'::character varying"))
    state_reason = Column(Text, nullable=False, server_default=text("''::text"))
    mandate_id = Column(UUID, nullable=True)
    # {executor_kind, executor_id, desktop_device_id, run_id}
    assignment = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # {kind: progress/waiting/ready/blocked/failed/dropped, summary, at}
    last_report = Column(JSONB, nullable=True)
    # {kind, token, payload}；只存恢复所需最小信息，不存敏感原文
    resume = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    priority = Column(String(16), nullable=False, server_default=text("'normal'::character varying"))
    expires_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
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


class WorkMandate(Base):
    """不可变授权快照：一个工作项为什么可以继续做、做到哪一步。"""

    __tablename__ = "work_mandate"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_work_mandate_id"),
        UniqueConstraint("work_item_id", name="uq_work_mandate_work_item"),
        Index("work_mandate_owner_created_idx", "owner_account_id", "created_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    work_item_id = Column(
        UUID, ForeignKey("work_item.id", name="fk_work_mandate_work_item_id_work_item"), nullable=False
    )
    owner_account_id = Column(
        UUID, ForeignKey("account.id", name="fk_work_mandate_owner_account_id_account"), nullable=False
    )
    # explicit / inferred
    strength = Column(String(16), nullable=False, server_default=text("'explicit'::character varying"))
    # task / conversation / tool
    scope = Column(String(32), nullable=False, server_default=text("'task'::character varying"))
    policy_version = Column(String(64), nullable=False, server_default=text("''::character varying"))
    matched_rules = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    consequence = Column(String(32), nullable=False, server_default=text("'unknown'::character varying"))
    tool_name = Column(String(128), nullable=False, server_default=text("''::character varying"))
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    revoke_reason = Column(Text, nullable=False, server_default=text("''::text"))
    created_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive
    )


class WorkItemEvent(Base):
    """工作项状态日志：只追加，用于解释「为什么现在在这个状态」。"""

    __tablename__ = "work_item_event"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_work_item_event_id"),
        Index("work_item_event_work_item_created_idx", "work_item_id", "created_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    work_item_id = Column(
        UUID, ForeignKey("work_item.id", name="fk_work_item_event_work_item_id_work_item"), nullable=False
    )
    event_type = Column(String(64), nullable=False)
    from_state = Column(String(32), nullable=False, server_default=text("''::character varying"))
    to_state = Column(String(32), nullable=False, server_default=text("''::character varying"))
    reason = Column(Text, nullable=False, server_default=text("''::text"))
    actor_type = Column(String(16), nullable=False, server_default=text("'system'::character varying"))
    payload = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive
    )
