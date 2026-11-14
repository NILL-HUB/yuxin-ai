"""Web Push 订阅（浏览器/系统推送服务端点）。

为什么单独建表而不是复用 `push_device`：原生推送（个推/友盟）按 **device_token**
寻址；Web Push 按 **订阅三元组**（endpoint + p256dh + auth）寻址，且 endpoint 由
浏览器厂商服务（FCM/Mozilla autopush/Apple）签发、随时可能 410 失效，需要独立的
失效计数与清理策略。

`endpoint_hash` 用 sha256 前 64 位：endpoint 本身是长 URL（可达数百字符），直接做
唯一索引既超长又不稳定；哈希后与 `account_id` 组唯一键，upsert 幂等。
"""

from datetime import UTC, datetime

from sqlalchemy import (
    UUID,
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class WebPushSubscription(Base):
    __tablename__ = "web_push_subscription"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_web_push_subscription_id"),
        UniqueConstraint(
            "account_id", "endpoint_hash", name="uq_web_push_subscription_account_endpoint"
        ),
        Index("web_push_subscription_account_active_idx", "account_id", "active"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(UUID, nullable=False)
    # 浏览器推送服务端点（完整 URL，仅服务端消费，不下发前端）
    endpoint = Column(Text, nullable=False)
    # endpoint 的 sha256 十六进制摘要（唯一键的一部分）
    endpoint_hash = Column(String(64), nullable=False)
    # 加密公钥与认证密钥（PushSubscription.toJSON().keys）
    p256dh = Column(String(512), nullable=False)
    auth = Column(String(256), nullable=False)
    user_agent = Column(String(1024), nullable=False, server_default=text("''::character varying"))
    # ios / android / desktop（仅展示与统计，不参与路由）
    platform = Column(String(32), nullable=False, server_default=text("''::character varying"))
    active = Column(Boolean, nullable=False, server_default=text("true"))
    # 连续失败次数（410/404 直接置失效；其它错误累计，超过阈值停用）
    failure_count = Column(Integer, nullable=False, server_default=text("0"))
    last_error = Column(Text, nullable=False, server_default=text("''::text"))
    last_success_at = Column(DateTime, nullable=True)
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
