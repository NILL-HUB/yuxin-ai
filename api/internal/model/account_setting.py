"""账号级设置（主题 / 隐私密码）。

与 `account` 一对一：一个账号一行。主题需要跨设备跟随账号；隐私密码是
记忆页与会话机密内容的第二道本地验证，和登录密码相互独立。
"""

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    UUID,
    text,
)

from internal.extension.database_extension import db
from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AccountSetting(Base):
    """账号设置（主题 + 隐私密码状态）。"""

    __tablename__ = "account_setting"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_account_setting_id"),
        Index("account_setting_account_id_uidx", "account_id", unique=True),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(
        UUID,
        ForeignKey("account.id", name="fk_account_setting_account_id_account"),
        nullable=False,
    )
    # UI 主题 id（barbie / barbie-dark）；NULL 表示账号从未显式选择过主题
    theme = Column(String(32), nullable=True)
    # 主动性档位（N2）：results_only / opportunities / autonomous
    proactivity_level = Column(
        String(32),
        nullable=False,
        server_default=text("'results_only'::character varying"),
        default="results_only",
    )
    # 用户级静默时段（小时，0-23，跨午夜）；start == end 表示不启用静默
    proactivity_quiet_start = Column(
        Integer, nullable=False, server_default=text("22"), default=22
    )
    proactivity_quiet_end = Column(
        Integer, nullable=False, server_default=text("8"), default=8
    )
    # 智能调节：小钰按用户活跃时段自动调整静默时段与主动性档位（默认开启）
    proactivity_auto_adjust = Column(
        Boolean, nullable=False, server_default=text("true"), default=True
    )
    # 用户时区（静默时段按该时区解释；默认中国时区）
    timezone = Column(
        String(64),
        nullable=False,
        server_default=text("'Asia/Shanghai'::character varying"),
        default="Asia/Shanghai",
    )
    # 生成内容是否附 AI 水印（默认关闭：商业素材不应带水印，
    # 用户在设置里主动打开才加；见 2026-12-03 需求）
    ai_watermark = Column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    # 行动授权（B-7）：用户只授权「后果」不授权工具。
    # true = 允许小钰自动执行该后果；false = 每次都要用户确认。
    # 读取/本机写入默认开启；对外发送、花钱、删除默认关闭（必须确认）。
    # 资金类无论开关如何都强制确认（平台硬约束，见 action_review_service）。
    grant_read = Column(Boolean, nullable=False, server_default=text("true"), default=True)
    grant_local_write = Column(Boolean, nullable=False, server_default=text("true"), default=True)
    grant_external_send = Column(Boolean, nullable=False, server_default=text("false"), default=False)
    grant_spend_money = Column(Boolean, nullable=False, server_default=text("false"), default=False)
    grant_delete = Column(Boolean, nullable=False, server_default=text("false"), default=False)
    # 隐私密码：PBKDF2 哈希 + 盐（base64），与登录密码同一套哈希实现
    privacy_pin_hash = Column(String(255), nullable=True)
    privacy_pin_salt = Column(String(255), nullable=True)
    privacy_pin_version = Column(Integer, nullable=False, server_default=text("1"))
    privacy_failed_count = Column(Integer, nullable=False, server_default=text("0"))
    privacy_locked_until = Column(DateTime, nullable=True)
    privacy_pin_set_at = Column(DateTime, nullable=True)
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
