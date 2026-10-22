"""用户长期目标（N3/P1-7）。

与「会话内 todo」的区别：todo 是一次任务的步骤清单（Redis，1 天），
goal 是跨会话存在的长期目标（DB），供主动式判断「这件事是否该提醒」。

最小闭环：
    - 用户/Agent 创建目标；
    - Agent 可更新进展（刷新 last_progress_at）；
    - 每日巩固检查超期未推进的目标，走决策内核提醒。
"""

from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    UUID,
    text,
)

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class UserGoal(Base):
    __tablename__ = "user_goal"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_user_goal_id"),
        Index("user_goal_account_status_idx", "account_id", "status"),
        Index("user_goal_account_progress_idx", "account_id", "last_progress_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(
        UUID, ForeignKey("account.id", name="fk_user_goal_account_id_account"), nullable=False
    )
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=False, server_default=text("''::text"))
    # active / paused / completed / archived
    status = Column(
        String(32), nullable=False, server_default=text("'active'::character varying")
    )
    target_date = Column(Date, nullable=True)
    last_progress_at = Column(DateTime, nullable=True)
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
