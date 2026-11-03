"""主动动态（小钰主动产出）模型。

定位：Agent 主动产出的统一着陆面（L0 静默级），不是推送队列。
- 默认只写这里，用户回来看；「错过有损失」的才由判断层升级为推送（后续节点）。
- ``reason`` 是每条动态必填的「为什么找你」——主动性的可解释性底线。
- ``feedback`` 是信任账本：用户对主动内容的态度会回流到记忆层（curated 记忆）。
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
    Boolean,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ProactiveFeedItem(Base):
    __tablename__ = "proactive_feed"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_proactive_feed_id"),
        UniqueConstraint(
            "owner_account_id",
            "source_type",
            "source_id",
            name="uq_proactive_feed_source",
        ),
        Index("proactive_feed_owner_created_idx", "owner_account_id", "created_at"),
        Index("proactive_feed_owner_status_idx", "owner_account_id", "status"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    owner_account_id = Column(
        UUID, ForeignKey("account.id"), nullable=False, index=True
    )
    # 类型：schedule_result / task_failed / goal_stalled / insight / system
    kind = Column(String(64), nullable=False, server_default=text("'system'::character varying"))
    title = Column(String(255), nullable=False, server_default=text("''::character varying"))
    summary = Column(Text, nullable=False, server_default=text("''::text"))
    # 为什么现在找用户（可解释性；N1 起为必填）
    reason = Column(Text, nullable=False, server_default=text("''::text"))
    payload = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    source_type = Column(String(64), nullable=False, server_default=text("''::character varying"))
    source_id = Column(String(255), nullable=False, server_default=text("''::character varying"))
    priority = Column(String(16), nullable=False, server_default=text("'normal'::character varying"))
    # unread / read / acted / dismissed
    status = Column(String(32), nullable=False, server_default=text("'unread'::character varying"))
    # 信任账本：useful / not_useful / mute_kind
    feedback = Column(String(32), nullable=True)
    feedback_at = Column(DateTime, nullable=True)
    # 注意力排序（2026-11-03）：是否需要人处理 + 3/2/1/0 注意力等级
    requires_action = Column(Boolean, nullable=False, server_default=text("false"))
    attention_rank = Column(Integer, nullable=False, server_default=text("0"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
