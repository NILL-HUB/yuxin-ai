from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, PrimaryKeyConstraint, String, Text, UUID, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ToolConfirmation(Base):
    __tablename__ = "tool_confirmation"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_tool_confirmation_id"),
        Index("tool_confirmation_owner_status_idx", "owner_account_id", "status"),
        Index("tool_confirmation_tool_name_idx", "tool_name"),
        # 兜底扫描（到期自动取消）走该复合索引
        Index("tool_confirmation_status_expires_idx", "status", "expires_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=False)
    tool_name = Column(String(255), nullable=False)
    risk_level = Column(
        String(64), nullable=False, server_default=text("'high'::character varying")
    )
    tool_input = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    status = Column(
        String(64), nullable=False, server_default=text("'pending'::character varying")
    )
    spent_credits = Column(Integer, nullable=False, server_default=text("0"))
    reason = Column(Text, nullable=False, server_default=text("''::text"))
    target_system = Column(String(255), nullable=True, server_default=text("''::character varying"))
    target_environment = Column(String(64), nullable=True, server_default=text("''::character varying"))
    execution_summary = Column(Text, nullable=True, server_default=text("''::text"))
    impact_scope = Column(Text, nullable=True, server_default=text("''::text"))
    rollback_strategy = Column(Text, nullable=True, server_default=text("''::text"))
    audit_hint = Column(Text, nullable=True, server_default=text("''::text"))
    # —— 审批中心 / 挂起-复活（P1）上下文 ——
    # 触发该确认的会话与消息（可空：非会话路径或历史记录）；审批中心据此展示来源，
    # 推送深链以 confirmation_id 为准（不依赖会话上下文）。
    conversation_id = Column(UUID, nullable=True)
    message_id = Column(UUID, nullable=True)
    # 兜底取消期限：到期仍未决的 pending 由定时任务置为 cancelled（不自动继续）。
    expires_at = Column(DateTime, nullable=True)
    # 短信通知发送时间（频控锚点：24 小时窗口计数 + 审计；发送成功才写入）
    sms_notified_at = Column(DateTime, nullable=True)
    # 挂起-复活（阶段 2）上下文：{suspended, thread_id, user_query}
    # suspended 由挂起实现置 True；复活分发器仅在 enabled 且 suspended 时触发（双保险）。
    resume_context = Column(JSONB, nullable=True)
    # 工作项生命周期投影（2026-11-03）：审批本身是一个「待人处理」工作项
    work_item_id = Column(UUID, nullable=True)
    updated_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), server_onupdate=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))

    owner_account = relationship("Account", foreign_keys=[owner_account_id], lazy="joined")
