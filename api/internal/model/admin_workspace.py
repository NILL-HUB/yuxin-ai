"""管理端 Agent 工作台：运行记录与统一待办。

两张表都是**管理端 Agent 自动化**的投影/台账，不混用用户端 `work_item`：
- `admin_agent_run`：对话 / invoke / 定时任务的统一运行记录；
- `admin_work_item`：待审批、失败任务等统一收件箱条目（由各来源投影生成）。
"""
from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UUID,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AdminAgentRun(Base):
    __tablename__ = "admin_agent_run"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_admin_agent_run_id"),
        ForeignKeyConstraint(
            ["agent_id"],
            ["admin_agent.id"],
            name="fk_admin_agent_run_agent_id_admin_agent",
            ondelete="SET NULL",
        ),
        ForeignKeyConstraint(
            ["admin_user_id"],
            ["admin_user.id"],
            name="fk_admin_agent_run_admin_user_id_admin_user",
            ondelete="CASCADE",
        ),
        Index("admin_agent_run_agent_started_idx", "agent_id", "started_at"),
        Index("admin_agent_run_admin_started_idx", "admin_user_id", "started_at"),
        Index("admin_agent_run_status_idx", "status"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    agent_id = Column(UUID, nullable=True)
    admin_user_id = Column(UUID, nullable=False)
    trigger = Column(String(32), nullable=False, server_default=text("'chat'::character varying"))
    status = Column(String(16), nullable=False, server_default=text("'running'::character varying"))
    started_at = Column(DateTime, nullable=False, default=_utcnow_naive)
    finished_at = Column(DateTime, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    tokens = Column(Integer, nullable=True)
    conversation_id = Column(UUID, nullable=True)
    schedule_run_id = Column(UUID, nullable=True)
    error_code = Column(String(64), nullable=False, server_default=text("''::character varying"))
    error_message = Column(Text, nullable=False, server_default=text("''::text"))
    summary = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))


class AdminWorkItem(Base):
    __tablename__ = "admin_work_item"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_admin_work_item_id"),
        ForeignKeyConstraint(
            ["admin_user_id"],
            ["admin_user.id"],
            name="fk_admin_work_item_admin_user_id_admin_user",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["admin_agent.id"],
            name="fk_admin_work_item_agent_id_admin_agent",
            ondelete="SET NULL",
        ),
        UniqueConstraint(
            "source_type",
            "source_id",
            "item_type",
            name="uq_admin_work_item_source_type_source_id_item_type",
        ),
        Index("admin_work_item_admin_status_idx", "admin_user_id", "status"),
        Index("admin_work_item_agent_created_idx", "agent_id", "created_at"),
        Index("admin_work_item_type_status_idx", "item_type", "status"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    admin_user_id = Column(UUID, nullable=False)
    agent_id = Column(UUID, nullable=True)
    item_type = Column(String(32), nullable=False)
    status = Column(String(16), nullable=False, server_default=text("'pending'::character varying"))
    risk = Column(String(16), nullable=False, server_default=text("'medium'::character varying"))
    title = Column(String(255), nullable=False, server_default=text("''::character varying"))
    summary = Column(Text, nullable=False, server_default=text("''::text"))
    payload = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    source_type = Column(String(32), nullable=False, server_default=text("''::character varying"))
    source_id = Column(String(128), nullable=False, server_default=text("''::character varying"))
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    resolved_at = Column(DateTime, nullable=True)
    resolved_by = Column(UUID, nullable=True)
