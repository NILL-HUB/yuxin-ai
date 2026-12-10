"""Agent 工作区与工作机（P1，2026-12-10）。

## 为什么需要

现有执行面全是「一次性」的：
- `code_interpreter` / `skill_exec` / `workflow_code` → 任务结束即销毁
- `browser_automation_worker` → 会话是持久的，但没有文件系统

用户要的是**24 小时待命**：用户关掉电脑，Agent 仍能继续干活；文件系统连续
（下载的文件第二天还在）。这就是常驻 Linux 容器 + 持久卷。

业界验证（Manus 泄露的 prompt）：`Linux sandbox environment` + `shell_*` +
`file_*` + `idle`（standby），**纯 headless，无 GUI**。

## 两张表的分工

| 表 | 谁 | 内容 |
|---|---|---|
| `agent_host` | 运维/调度 | 工作机注册、容量、心跳、状态（healthy/draining/offline） |
| `agent_workspace` | 用户 | 一个会员一个工作区：所在主机、容器标识、规格、最后活跃时间 |

## 关键约束

- `agent_workspace.account_id` 唯一：一个会员一个工作区（不开放多开）
- `host_id` 是**粘性**依据：用户的卷在那台机器上，必须回到同一台
- `container_count` 由心跳上报，调度器据此判断容量（不靠本地推算）
"""

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AgentHost(Base):
    """一台专用工作机（跑 agent-host daemon + 用户容器）。

    与主项目**物理隔离**：独立云服务器、独立安全组。主项目只通过内网
    HTTPS + token 调用它的 daemon。
    """

    __tablename__ = "agent_host"

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"), primary_key=True)
    name = Column(String(64), nullable=False, server_default=text("''::character varying"))
    # daemon 的内网地址，如 https://10.0.1.11:8790（8768 是桌面端 render worker）
    endpoint = Column(String(255), nullable=False, server_default=text("''::character varying"))
    # 区域/机房，便于就近分配（首版单区域可留空）
    region = Column(String(32), nullable=False, server_default=text("''::character varying"))
    # 鉴权 token（每机独立；主项目 → 工作机 单向）
    # Fernet 密文（凭证唯一入口：tool_credential_encryptor），明文不落库
    auth_token = Column(Text, nullable=False, server_default=text("''::text"))
    # 单机容器容量上限（按宿主规格推算，admin 可调）
    max_containers = Column(Integer, nullable=False, server_default=text("12"))
    # daemon 心跳上报的实时容器数（调度器据此选机）
    container_count = Column(Integer, nullable=False, server_default=text("0"))
    # healthy / draining / offline
    status = Column(String(16), nullable=False, server_default=text("'healthy'::character varying"))
    last_heartbeat_at = Column(DateTime, nullable=True)
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    created_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)")
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )

    __table_args__ = (
        Index("agent_host_status_idx", "status"),
        Index("agent_host_endpoint_unique_idx", "endpoint", unique=True),
    )


class AgentWorkspace(Base):
    """一个会员的常驻工作区（对应工作机上的一台容器 + 一个持久卷）。"""

    __tablename__ = "agent_workspace"

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"), primary_key=True)
    account_id = Column(UUID, nullable=False)
    # 粘性：用户下次唤醒必须回到同一台（卷在那台机器上）
    host_id = Column(UUID, nullable=True)
    # 工作机 daemon 侧的容器标识（daemon 生成，主项目只存不解析）
    container_id = Column(String(128), nullable=False, server_default=text("''::character varying"))
    container_name = Column(String(128), nullable=False, server_default=text("''::character varying"))
    # provisioning / running / stopped / error / destroyed
    status = Column(String(16), nullable=False, server_default=text("'provisioning'::character varying"))
    # 规格（默认 1C1G/10GB；admin 可按会员等级调整）
    vcpu = Column(Integer, nullable=False, server_default=text("1"))
    mem_mb = Column(Integer, nullable=False, server_default=text("1024"))
    disk_gb = Column(Integer, nullable=False, server_default=text("10"))
    # 挂载点（容器内路径，首版固定 /work，留字段便于将来多卷）
    workdir = Column(String(64), nullable=False, server_default=text("'/work'::character varying"))
    # 最近一次实际执行/唤醒的时间（空闲 stop 与沉睡回收都看它）
    last_active_at = Column(DateTime, nullable=True)
    # 最近一次错误（status=error 时的可读原因）
    last_error = Column(String(512), nullable=False, server_default=text("''::character varying"))
    created_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)")
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )

    __table_args__ = (
        Index("agent_workspace_account_unique_idx", "account_id", unique=True),
        Index("agent_workspace_host_idx", "host_id"),
        Index("agent_workspace_status_idx", "status"),
    )
