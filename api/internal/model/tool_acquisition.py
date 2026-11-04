"""能力缺口事件与工具获取提案。

链路：缺工具信号（request_more_tools 未命中 / capability_gap 归因 / 工具失败）
→ 按能力描述聚合 → 达阈值生成 `ToolAcquisitionProposal` → 分级审批
→ 安装为 mcp_provider/skill_package/cli_provider → 观察期 → 转正或回滚。

防重按用户要求**不设每日配额**：关键词精确防重 + 语义向量防重，命中即拒绝
（`ToolAcquisitionService.create_proposal` 内实现）。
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


class CapabilityGapEvent(Base):
    """一次「当前工具池无法满足」的可观测记录（唯一证据来源）。"""

    __tablename__ = "capability_gap_event"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_capability_gap_event_id"),
        Index("capability_gap_event_gap_key_created_idx", "gap_key", "created_at"),
        Index("capability_gap_event_account_created_idx", "account_id", "created_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    # 归一化能力描述（关键词防重主键）
    gap_key = Column(String(512), nullable=False)
    # 原始能力描述（人/模型可读，语义防重输入）
    capability_descriptor = Column(Text, nullable=False, server_default=text("''"))
    # request_more_tools_miss / capability_gap_attribution / tool_failure
    source = Column(String(64), nullable=False)
    account_id = Column(UUID, nullable=True)
    conversation_id = Column(UUID, nullable=True)
    message_id = Column(UUID, nullable=True)
    task_episode_id = Column(UUID, nullable=True)
    tool_hint = Column(String(256), nullable=False, server_default=text("''::character varying"))
    reason = Column(Text, nullable=False, server_default=text("''"))
    # 运行时申请时的上下文快照（工具池里最接近的候选、失败原因等）
    evidence = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at = Column(
        DateTime,
        nullable=False,
        default=_utcnow_naive,
        server_default=text("CURRENT_TIMESTAMP(0)"),
    )


class ToolAcquisitionProposal(Base):
    """工具获取提案：从「缺什么」到「装什么」的审批载体。"""

    __tablename__ = "tool_acquisition_proposal"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_tool_acquisition_proposal_id"),
        Index("tool_acquisition_proposal_status_created_idx", "status", "created_at"),
        Index("tool_acquisition_proposal_gap_key_idx", "gap_key"),
        Index("tool_acquisition_proposal_tier_idx", "approval_tier"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    # pending / auto_approved / approved / rejected / denied_duplicate / applied / rolled_back / expired
    status = Column(String(32), nullable=False, server_default=text("'pending'::character varying"))
    gap_key = Column(String(512), nullable=False)
    gap_descriptor = Column(Text, nullable=False, server_default=text("''"))
    # 证据包：样本会话、miss 次数、涉及账号数、相似候选、失败原因
    evidence = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # 候选来源：local_existing / catalog / self_build
    candidates = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    recommended_action = Column(
        String(32), nullable=False, server_default=text("''::character varying")
    )
    selected_candidate = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # A/B/C/D 四档（规则引擎判定，LLM 不给结论）
    approval_tier = Column(String(8), nullable=False, server_default=text("'C'::character varying"))
    risk_level = Column(String(32), nullable=False, server_default=text("'medium'::character varying"))
    decision_reason = Column(Text, nullable=False, server_default=text("''"))
    # 语义防重向量（1024 维 float 列表，JSONB 存储；比对在服务层做）
    gap_embedding = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    dedupe_similarity = Column(String(16), nullable=False, server_default=text("''::character varying"))
    proposer_agent = Column(String(64), nullable=False, server_default=text("'tool_acquisition'::character varying"))
    reviewer_agent = Column(String(64), nullable=False, server_default=text("''::character varying"))
    reviewed_at = Column(DateTime, nullable=True)
    review_comment = Column(Text, nullable=False, server_default=text("''"))
    # 安装结果
    installed_source_type = Column(String(32), nullable=False, server_default=text("''::character varying"))
    installed_provider_id = Column(String(128), nullable=True)
    installed_tool_id = Column(String(160), nullable=False, server_default=text("''::character varying"))
    applied_at = Column(DateTime, nullable=True)
    # 观察期结束时间（A 档 7 天 / B 档 14 天；到期按使用数据转正或回滚）
    observation_until = Column(DateTime, nullable=True)
    observation_result = Column(
        String(32), nullable=False, server_default=text("''::character varying")
    )
    rolled_back_at = Column(DateTime, nullable=True)
    rollback_reason = Column(Text, nullable=False, server_default=text("''"))
    created_at = Column(
        DateTime,
        nullable=False,
        default=_utcnow_naive,
        server_default=text("CURRENT_TIMESTAMP(0)"),
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        default=_utcnow_naive,
        server_default=text("CURRENT_TIMESTAMP(0)"),
    )
