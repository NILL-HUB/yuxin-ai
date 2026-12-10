"""行动审查审计与单槽撤销（B-7）。

两张表各司其职：
- ``agent_action_review``：每次「要不要确认」的判定留痕（规则命中 + 模型结论）；
- ``agent_undo_entry``：只保留最近一次可逆动作，下一步操作即覆盖（单槽语义）。
"""

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    UUID,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AgentActionReview(Base):
    """一次行动审查的审计记录（不是审批单，审批仍走 tool_confirmation）。"""

    __tablename__ = "agent_action_review"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_agent_action_review_id"),
        Index(
            "agent_action_review_account_created_idx",
            "account_id",
            "created_at",
        ),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(
        UUID,
        ForeignKey("account.id", name="fk_agent_action_review_account_id_account"),
        nullable=False,
    )
    conversation_id = Column(UUID, nullable=True)
    tool_name = Column(String(128), nullable=False, server_default=text("''::character varying"))
    consequence = Column(String(32), nullable=False, server_default=text("'unknown'::character varying"))
    # auto_allow / require_confirm / deny
    outcome = Column(String(32), nullable=False, server_default=text("'require_confirm'::character varying"))
    rule_reason = Column(Text, nullable=False, server_default=text("''::text"))
    rule_hits = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    model_verdict = Column(JSONB, nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )


class AgentUndoEntry(Base):
    """单槽撤销记录：同一会话只保留一条 active，下一步操作覆盖上一条。"""

    __tablename__ = "agent_undo_entry"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_agent_undo_entry_id"),
        Index(
            "agent_undo_entry_owner_status_idx",
            "account_id",
            "conversation_id",
            "status",
        ),
        Index("agent_undo_entry_account_created_idx", "account_id", "created_at"),
        # 单槽撤销的**结构性**保证：同一槽位同时只允许一条 active。
        # 应用层「先 supersede 再 insert」在并发登记时会漏（实测同一批两个任务
        # 间隔 0.5ms 各插一条 active，用户点一次撤销只撤一条、刷新又出现）。
        Index(
            "agent_undo_entry_single_active_idx",
            "account_id",
            text(
                "COALESCE(conversation_id, "
                "'00000000-0000-0000-0000-000000000000'::uuid)"
            ),
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(
        UUID,
        ForeignKey("account.id", name="fk_agent_undo_entry_account_id_account"),
        nullable=False,
    )
    conversation_id = Column(UUID, nullable=True)
    action_type = Column(String(64), nullable=False, server_default=text("''::character varying"))
    target_type = Column(String(64), nullable=False, server_default=text("''::character varying"))
    target_id = Column(String(128), nullable=False, server_default=text("''::character varying"))
    summary = Column(Text, nullable=False, server_default=text("''::text"))
    before_snapshot = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    compensation = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    reversible = Column(Boolean, nullable=False, server_default=text("true"), default=True)
    # active / superseded / undone / invalid / irreversible
    status = Column(String(24), nullable=False, server_default=text("'active'::character varying"))
    created_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    superseded_at = Column(DateTime, nullable=True)
    undone_at = Column(DateTime, nullable=True)
