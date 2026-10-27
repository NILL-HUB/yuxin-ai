"""用户级「以后不再询问」授权（B-7 用户审批面）。

与 ``account_setting.grant_*`` 的区别：
    - ``grant_*`` 是**后果级**开关（读/本机写/对外/花钱/删除）；
    - 本表是**工具级**持久授权：用户在审批卡片勾选「以后不再询问」，
      或对小钰说「这种事以后直接做」，即写入一条 (account_id, tool_name)。

安全边界（由 ActionReviewService 强制，不在本服务内判断）：
    - 资金、凭据变更、不可逆删除、管理员强制确认的工具不可授权；
    - 授权只影响「要不要弹确认」，不放行任何平台红线。
"""

from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    UUID,
    text,
)

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class UserToolGrant(Base):
    __tablename__ = "user_tool_grant"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_user_tool_grant_id"),
        UniqueConstraint("account_id", "tool_name", name="uq_user_tool_grant_account_tool"),
        Index("user_tool_grant_account_idx", "account_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(
        UUID,
        ForeignKey("account.id", name="fk_user_tool_grant_account_id_account"),
        nullable=False,
    )
    tool_name = Column(String(128), nullable=False, server_default=text("''::character varying"))
    consequence = Column(String(32), nullable=False, server_default=text("'unknown'::character varying"))
    # card = 审批卡勾选；natural_language = 对话里明确授权
    source = Column(String(32), nullable=False, server_default=text("'card'::character varying"))
    reason = Column(Text, nullable=False, server_default=text("''::text"))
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
