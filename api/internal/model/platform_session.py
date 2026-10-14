from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID

from internal.extension.database_extension import db
from internal.lib.helper import utc_now_naive


class PlatformSession(db.Model):
    """内容平台登录态（按「账号 × 平台」唯一）。

    **为什么需要**：小红书/抖音等平台的「自己账号作品列表」与「发布」都要登录态，
    而公开内容免登录即可解析（已实测）。登录态由**桌面端内置浏览器**采集（真实 IP +
    真实 Chromium + `persist:` 持久分区，风控友好），上报后加密落库；后续任务在用户
    电脑上带登录态执行（读作品 / 半自动发布）。

    **安全约束**：
    - `storage_state_encrypted` 存加密后的 storage_state（cookies + origins），
      走 `tool_credential_encryptor` 单一权威，**禁止明文入库**；
    - 对外接口只回脱敏信息（是否有登录、最近校验时间、设备），**绝不回传 cookie**；
    - 用户可一键退出（删除记录 + 清桌面端分区）。
    """

    __tablename__ = "platform_session"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_platform_session_id"),
        UniqueConstraint(
            "owner_account_id", "platform", name="platform_session_owner_platform_uniq"
        ),
        Index("platform_session_owner_idx", "owner_account_id"),
        Index("platform_session_status_idx", "status"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=False)
    # 平台标识：xhs / douyin / ...（注册表见 PlatformSessionService.PLATFORMS）
    platform = Column(String(32), nullable=False)
    # active / expired：失效由使用前校验写入（expired 时提示重新扫码，不静默降级）
    status = Column(String(32), nullable=False, server_default=text("'active'::character varying"))
    # storage_state（cookies + origins）加密后的 JSON 字符串
    storage_state_encrypted = Column(Text, nullable=False, server_default=text("''::text"))
    # 采集该登录态的桌面设备（多设备时必须知道会话在哪台机器上）
    device_id = Column(String(128), nullable=False, server_default=text("''::character varying"))
    # 登录二维码（data URL 文本）：桌面端把登录窗口里的二维码截图上报，前端在**对话内**
    # 直接展示让用户扫；登录成功/窗口关闭即清空。存文本而非对象存储：一次扫码的临时图，
    # 不值得走资产链路（也避免用户扫码前就产生云端资产）。
    qr_image = Column(Text, nullable=False, server_default=text("''::text"))
    qr_updated_at = Column(DateTime, nullable=True)
    last_verified_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=False, server_default=text("''::text"))
    created_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), default=utc_now_naive
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=utc_now_naive,
    )
