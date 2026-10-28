"""垂直 App 自进化状态（指挥官 = 小钰 的进化账本）。

记录「重复任务签名 → 由进化创建的平台 App」的对应关系与进化节奏：
- 同一签名只建一个 App（签名唯一）；
- 每次进化记录样本量与时间，避免频繁抖动；
- 与提案审批联动：批准后回填 app_id。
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
    UUID,
    text,
)

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AgentEvolutionState(Base):
    __tablename__ = "agent_evolution_state"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_agent_evolution_state_id"),
        Index("agent_evolution_state_signature_uidx", "source_signature", unique=True),
        Index("agent_evolution_state_app_idx", "app_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    # 归一化任务签名（TaskEpisode.task_signature）
    source_signature = Column(String(255), nullable=False)
    cluster_category = Column(String(64), nullable=False, server_default=text("''::character varying"))
    # 审批通过后回填
    app_id = Column(UUID, nullable=True)
    last_proposal_id = Column(UUID, nullable=True)
    # 上次进化时的样本数（用于判断是否又积累了足够新样本）
    last_sample_count = Column(Integer, nullable=False, server_default=text("0"))
    evolution_count = Column(Integer, nullable=False, server_default=text("0"))
    last_evolved_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=False, server_default=text("''::text"))
    created_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
