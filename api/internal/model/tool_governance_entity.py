from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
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


class ToolGovernancePolicy(Base):
    __tablename__ = "tool_governance_policy"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_tool_governance_policy_id"),
        Index("tool_governance_policy_tool_id_idx", "tool_id"),
        Index("tool_governance_policy_source_type_idx", "source_type"),
        Index("tool_governance_policy_risk_level_idx", "risk_level"),
        Index("tool_governance_policy_enabled_idx", "enabled"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    tool_id = Column(String(128), nullable=False)
    tool_name = Column(String(256), nullable=False, server_default=text("''::character varying"))
    source_type = Column(String(64), nullable=False, server_default=text("'builtin'::character varying"))
    provider_id = Column(String(128), nullable=True)
    risk_level = Column(String(32), nullable=False, server_default=text("'low'::character varying"))
    allowed_pools = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    require_confirmation = Column(Boolean, nullable=False, server_default=text("false"))
    # 执行契约：NULL = 沿用 ToolRuntime 默认策略（按名称/模块推断）。
    # 由 admin 工具治理页编辑，运行时经 tool_policy_overrides 读取，变更走审计。
    execution_mode = Column(String(16), nullable=True)
    timeout_kind = Column(String(16), nullable=True)
    timeout_ms = Column(Integer, nullable=True)
    cancellation_supported = Column(Boolean, nullable=True)
    max_concurrency = Column(Integer, nullable=True)
    description = Column(Text, nullable=True)
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))
