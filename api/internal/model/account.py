from sqlalchemy import (
    Boolean,
    Column,
    UUID,
    String,
    DateTime,
    Integer,
    text,
    PrimaryKeyConstraint,
    Index,
)
from datetime import UTC, datetime

from internal.extension.database_extension import db
from pkg.sqlalchemy import Base


from .conversation import Conversation
from ..entity.conversation_entity import InvokeFrom


def _utcnow_naive() -> datetime:
    """返回无时区的 UTC 时间，兼容数据库 DateTime 列且避免 utcnow 退化警告。"""
    return datetime.now(UTC).replace(tzinfo=None)
class Account(Base):
    """账号模型"""
    __tablename__ = "account"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_account_id"),
        Index("account_email_idx", "email"),
        Index("account_username_idx", "username"),
        Index("account_user_no_uidx", "user_no", unique=True),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    # 用户ID：注册时随机分配 8 位数字，用户可在设置里改为 6~32 位数字（首位非 0）；
    # 唯一索引保证不可重复，可替代用户名登录（用户名允许中文后解决输入成本）
    user_no = Column(String(32), nullable=False, server_default=text("''::character varying"))
    # 上次修改用户ID的时间：用于「自然月只能改一次」判定（NULL = 从未改过）
    user_no_changed_at = Column(DateTime, nullable=True)
    username = Column(String(64), nullable=False, server_default=text("''::character varying"))
    email = Column(String(255), nullable=False, server_default=text("''::character varying"))
    email_verified_at = Column(DateTime, nullable=True)
    phone = Column(String(32), nullable=False, server_default=text("''::character varying"))
    phone_verified_at = Column(DateTime, nullable=True)
    # 短信审批通知开关（审批页可关；默认开启——对用户无额外成本、只降低漏通知）
    sms_notify_enabled = Column(Boolean, nullable=False, server_default=text("true"))
    avatar = Column(String(255), nullable=False, server_default=text("''::character varying"))
    password = Column(String(255), nullable=True, server_default=text("''::character varying"))
    password_salt = Column(String(255), nullable=True, server_default=text("''::character varying"))
    # 密码哈希格式版本：1=PBKDF2 10k 迭代（历史），2=PBKDF2 600k 迭代（当前）
    password_version = Column(Integer, nullable=False, server_default=text("'1'"))
    # 密码最近变更时间：用于密码修改后立即使旧登录会话失效
    password_changed_at = Column(DateTime, nullable=True)
    status = Column(String(64), nullable=False, server_default=text("'active'::character varying"))
    disabled_at = Column(DateTime, nullable=True)
    disabled_by = Column(UUID, nullable=True)
    disabled_reason = Column(String(1024), nullable=False, server_default=text("''::character varying"))
    # 账号删除（注销，不可逆）：status='deleted' 时由管理员删除触发，禁止登录
    deleted_at = Column(DateTime, nullable=True)
    deleted_by = Column(UUID, nullable=True)
    deleted_reason = Column(String(1024), nullable=False, server_default=text("''::character varying"))
    assistant_agent_conversation_id = Column(UUID, nullable=True)  # 辅助智能体会话id
    last_login_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    last_login_ip = Column(String(255), nullable=False, server_default=text("''::character varying"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))

    @property
    def is_password_set(self) -> bool:
        """只读属性，获取当前账号的密码是否设置"""
        return self.password is not None and self.password != ""

    @property
    def is_disabled(self) -> bool:
        return self.status == "disabled"

    @property
    def is_deleted(self) -> bool:
        return self.status == "deleted"

    @property
    def is_recycled(self) -> bool:
        """账号是否已被删除并进入回收站（锁定态：禁止登录，数据与资产保留，可恢复）。"""
        return self.status == "recycled"

    @property
    def assistant_agent_conversation(self) -> "Conversation":
        """只读属性，返回当前账号的辅助Agent会话"""
        conversation = db.session.query(Conversation).get(
            self.assistant_agent_conversation_id
        ) if self.assistant_agent_conversation_id else None

        # 1.1 如果会话已删除/归属异常/来源异常，则视为无效会话
        if conversation and (
            conversation.is_deleted
            or conversation.created_by != self.id
            or conversation.invoke_from != InvokeFrom.ASSISTANT_AGENT.value
        ):
            conversation = None

        # 2.判断会话信息是否存在，如果不存在则创建一个空会话
        if not self.assistant_agent_conversation_id or not conversation:
            # 2.1 获取辅助Agent应用id（DB 按名称解析；失败回退 env，占位符时报错）
            from internal.service.assistant_agent_resolver import resolve_assistant_agent_app_id

            assistant_agent_id = resolve_assistant_agent_app_id(db)
            # 3.开启自动提交上下文
            with db.auto_commit():
                # 4.创建辅助Agent会话
                conversation = Conversation(
                    app_id=assistant_agent_id,
                    name="New Conversation",
                    invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
                    created_by=self.id,
                )
                db.session.add(conversation)
                db.session.flush()

                # 5.更新当前账号的辅助Agent会话id
                self.assistant_agent_conversation_id = conversation.id

        return conversation


class AccountOAuth(Base):
    """账号与第三方授权认证记录表"""
    __tablename__ = "account_oauth"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_account_oauth_id"),
        Index("account_oauth_account_id_idx", "account_id"),
        Index("account_oauth_openid_provider_idx", "openid", "provider"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(UUID, nullable=False)
    provider = Column(String(255), nullable=False, server_default=text("''::character varying"))
    openid = Column(String(255), nullable=False, server_default=text("''::character varying"))
    encrypted_token = Column(String(255), nullable=False, server_default=text("''::character varying"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))


class AccountSession(Base):
    """账号登录会话记录表"""
    __tablename__ = "account_session"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_account_session_id"),
        Index("account_session_account_id_idx", "account_id"),
        Index("account_session_revoked_at_idx", "revoked_at"),
        Index("account_session_expires_at_idx", "expires_at"),
        Index("account_session_account_client_idx", "account_id", "client_type"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(UUID, nullable=False)
    user_agent = Column(String(1024), nullable=False, server_default=text("''::character varying"))
    # 客户端类型（web / desktop / mobile）：登录吊销按它**分环境隔离**——网页登录不再
    # 顶掉桌面端会话（否则桌面端设备注册 401、本机能力整条不可用；见 account_service._resolve_client_type）
    client_type = Column(
        String(32), nullable=False, server_default=text("'web'::character varying")
    )
    # 设备标识（Web 端由前端生成并持久化在 localStorage；桌面/移动由客户端注入）。
    # 登录吊销的第二维度：**同一 client_type 内按 device_id 隔离**——
    # 「家里电脑 + 公司电脑」各自独立会话、互不顶掉；同一台机器开多个标签页
    # 共用同一 device_id（同一 token），并行任务完全不受影响。
    # 为空表示旧会话/客户端未上报，退化为「同 client_type 单会话」的既有行为。
    device_id = Column(
        String(128), nullable=False, server_default=text("''::character varying")
    )
    last_login_ip = Column(String(255), nullable=False, server_default=text("''::character varying"))
    last_active_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))

    @property
    def is_active(self) -> bool:
        """只读属性，判断当前会话是否仍然有效。"""
        if self.revoked_at is not None:
            return False
        if self.expires_at is None:
            return True
        return self.expires_at >= _utcnow_naive()
