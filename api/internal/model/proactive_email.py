"""主动邮件通道模型：外发通知（outbox）与回复接收（inbound）。

为什么需要两张表：
- outbox 记录「系统发过什么」——回复匹配靠 RFC ``Message-ID`` / 主题 token，
  并且要能回答「这封通知用户回没回」；
- inbound 以邮件 ``Message-ID`` 唯一约束做去重——IMAP 轮询 + 任务重试是常态，
  没有唯一键就会把同一封回复执行多次。

归属与清理：
- outbox/inbound 都是用户私有通信记录，账号删除时一并级联删除；
- ``feed_id`` 不建外键：主动动态可能被清理，但已发出的邮件仍需可追溯。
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
    text,
)
from sqlalchemy.dialects.postgresql import UUID

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ProactiveEmailOutbox(Base):
    __tablename__ = "proactive_email_outbox"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_proactive_email_outbox_id"),
        Index("proactive_email_outbox_account_idx", "account_id", "sent_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(
        UUID, ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    feed_id = Column(UUID, nullable=True)
    # 回复投递时 if 命中：复用原会话；为空则新建会话
    conversation_id = Column(UUID, nullable=True)
    message_id = Column(UUID, nullable=True)
    # RFC Message-ID（含尖括号），唯一，回复的 In-Reply-To/References 与它匹配
    message_id_header = Column(
        String(512), nullable=False, server_default=text("''::character varying")
    )
    token = Column(
        String(64), nullable=False, server_default=text("''::character varying")
    )
    to_email = Column(
        String(255), nullable=False, server_default=text("''::character varying")
    )
    subject = Column(
        String(512), nullable=False, server_default=text("''::character varying")
    )
    # sent / replied（首次回复后置 replied，但**不阻断后续轮次**）
    status = Column(
        String(32), nullable=False, server_default=text("'sent'::character varying")
    )
    # 邮件线程：用户最近一封回复 / 小钰最近一封回信的 RFC Message-ID。
    # 同一主题允许多轮往返，回信靠 In-Reply-To 串到用户上一封邮件上。
    last_inbound_message_id = Column(
        String(512), nullable=False, server_default=text("''::character varying")
    )
    last_agent_message_id = Column(
        String(512), nullable=False, server_default=text("''::character varying")
    )
    turn_count = Column(Integer, nullable=False, server_default=text("0"))
    error = Column(Text, nullable=False, server_default=text("''::text"))
    sent_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)")
    )
    replied_at = Column(DateTime, nullable=True)


class ProactiveEmailInbound(Base):
    __tablename__ = "proactive_email_inbound"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_proactive_email_inbound_id"),
        Index("proactive_email_inbound_account_idx", "account_id", "received_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    # 邮件的 RFC Message-ID：唯一约束是「同一回复只执行一次」的唯一权威
    message_id = Column(String(512), nullable=False, unique=True)
    account_id = Column(
        UUID, ForeignKey("account.id", ondelete="CASCADE"), nullable=True
    )
    outbox_id = Column(
        UUID,
        ForeignKey("proactive_email_outbox.id", ondelete="SET NULL"),
        nullable=True,
    )
    from_email = Column(
        String(255), nullable=False, server_default=text("''::character varying")
    )
    subject = Column(
        String(512), nullable=False, server_default=text("''::character varying")
    )
    body_text = Column(Text, nullable=False, server_default=text("''::text"))
    # processed / ignored / failed
    status = Column(
        String(32), nullable=False, server_default=text("'processed'::character varying")
    )
    error = Column(Text, nullable=False, server_default=text("''::text"))
    received_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)")
    )
    processed_at = Column(DateTime, nullable=True)
