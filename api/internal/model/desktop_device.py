"""桌面设备注册模型。

解决「服务端 → 宿主机 worker」调用断链：桌面端每次启动用随机 token 注入本机
worker，服务端**无从获知**该 token，导致 `DESKTOP_BRIDGE_*` 静态配置永远对不上。

本表让桌面端在登录后主动注册自己的 bridge 访问信息（origin + token 密文），
服务端按 `account_id` 动态解析，替代静态环境变量。
"""
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Index,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class DesktopDevice(Base):
    """桌面客户端设备注册记录。

    一个账号可注册多台设备；同一 device_id 重复注册为幂等更新（UPSERT）。

    `machine_key` 是**物理机器身份**（主机名 + 平台 + 架构的归一值），与 `device_id`
    是两件事：`device_id` 存在客户端 userData 里，换安装形态（生产版 ↔ Dev 版）或
    重装后 userData 不同就会生成新的 device_id，同一台机器因此出现多条「设备」；
    机器身份不变。会话归属仍按 `device_id`（历史数据无需迁移），但**判定「这台机器
    现在是否在线」必须按 machine_key 归并**，否则旧 device_id 被解绑后，机器明明
    以新身份在线，历史会话却被判离线（2026-12-03 实测：81 条会话误判离线）。
    """
    __tablename__ = "desktop_device"

    id = Column(UUID, primary_key=True, server_default=text("uuid_generate_v4()"))
    # 桌面端持久化的稳定设备标识（客户端生成，跨重启不变；换 userData 会变）
    device_id = Column(String(128), nullable=False)
    account_id = Column(UUID, nullable=False)
    # 物理机器身份（同机多安装形态归并键）；空串 = 旧客户端未上报，退化为按 device_id 判
    machine_key = Column(String(255), nullable=False, server_default=text("''::character varying"))
    # 设备展示名 / 平台（win32 / darwin / linux）
    name = Column(String(128), nullable=False, server_default=text("''::character varying"))
    platform = Column(String(32), nullable=False, server_default=text("''::character varying"))
    # 系统明细（桌面端注册时上报；展示成「Windows 11 25H2 · x64 · v0.1.50」）：
    # platform 是 Node 的 process.platform（win32），不是位数也不是系统版本。
    os_name = Column(String(64), nullable=False, server_default=text("''::character varying"))
    os_version = Column(String(64), nullable=False, server_default=text("''::character varying"))
    arch = Column(String(32), nullable=False, server_default=text("''::character varying"))
    client_version = Column(String(32), nullable=False, server_default=text("''::character varying"))
    # 宿主机 bridge 地址：服务端容器内的可达地址（如 http://host.docker.internal:9876）
    bridge_origin = Column(String(255), nullable=False, server_default=text("''::character varying"))
    # bridge 访问令牌密文（Fernet 加密，复用工具凭证密钥）
    bridge_token_encrypted = Column(String(512), nullable=False, server_default=text("''::character varying"))
    # 是否作为该账号的默认设备（用于多设备时的解析优先级）
    is_default = Column(Boolean, nullable=False, server_default=text("true"), default=True)
    # online / offline / revoked
    status = Column(String(16), nullable=False, server_default=text("'online'::character varying"))
    last_seen_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )

    __table_args__ = (
        Index("desktop_device_account_idx", "account_id"),
        Index("desktop_device_device_id_idx", "device_id"),
        Index("desktop_device_machine_key_idx", "account_id", "machine_key"),
    )
