"""Agent 创建提案（指挥官提案 → 管理员审批 → 自动创建发布）。

归属：创建出的 App 属于平台（`account_id=NULL`），用户只使用。
状态机：`pending → approved/rejected`；批准后自动创建并发布，成功 `created`、失败 `failed`。
"""
from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    DateTime,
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


class AgentCreationProposal(Base):
    __tablename__ = "agent_creation_proposal"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_agent_creation_proposal_id"),
        Index("agent_creation_proposal_status_created_idx", "status", "created_at"),
        Index("agent_creation_proposal_account_idx", "account_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    status = Column(
        String(32), nullable=False, server_default=text("'pending'::character varying")
    )
    proposer_agent = Column(
        String(64), nullable=False, server_default=text("'conductor'::character varying")
    )
    # 触发用户（仅归因，不代表归属）
    account_id = Column(UUID, nullable=True)
    requirement = Column(Text, nullable=False, server_default=text("''::text"))
    # 能力指纹：capabilities + task_types + 工具集摘要（P2 再上向量）
    capability_fingerprint = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    similar_agents = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # 建议配置：name/description/preset_prompt/model_config/tools/knowledge_base_ids/workflows/agent_metadata
    draft_config = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    created_app_id = Column(UUID, nullable=True)
    reviewed_by = Column(UUID, nullable=True)
    review_comment = Column(Text, nullable=False, server_default=text("''::text"))
    reviewed_at = Column(DateTime, nullable=True)
    failure_reason = Column(Text, nullable=False, server_default=text("''::text"))

    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
