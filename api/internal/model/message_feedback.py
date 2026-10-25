"""消息级用户反馈：点赞/点踩（原因可选）。

与 `routing_quality_feedback`（管理员对路由质量打分）职责不同——本表是**终端用户
对某条回答**的直接评价，是质量信号里优先级最高、样本最稀疏的一类：

- 一条负反馈 = 一条待验证假设（优先标 unresolved 并进入归因），不是修改指令；
- 按 `(account_id, message_id)` 唯一，用户改评覆盖同一行，保留最近 5 条历史。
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
from sqlalchemy.dialects.postgresql import JSONB

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class MessageFeedback(Base):
    __tablename__ = "message_feedback"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_message_feedback_id"),
        Index(
            "message_feedback_account_message_uniq",
            "account_id",
            "message_id",
            unique=True,
        ),
        Index("message_feedback_conversation_idx", "conversation_id"),
        Index("message_feedback_rating_created_idx", "rating", "created_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(UUID, nullable=False)
    app_id = Column(UUID, nullable=True)
    conversation_id = Column(UUID, nullable=False)
    message_id = Column(UUID, nullable=False)

    rating = Column(String(16), nullable=False)  # positive / negative / neutral（由 score 派生）
    # 1-5 星评分；旧数据（赞/踩时代）为空
    score = Column(Integer, nullable=True)
    reason = Column(String(64), nullable=False, server_default=text("''::character varying"))
    comment = Column(Text, nullable=False, server_default=text("''::text"))
    source = Column(
        String(32), nullable=False, server_default=text("'message_actions'::character varying")
    )
    extra = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
