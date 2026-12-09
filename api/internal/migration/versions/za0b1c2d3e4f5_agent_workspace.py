"""agent host & workspace (P1)

Revision ID: za0b1c2d3e4f5
Revises: z9b0c1d2e3f4
Create Date: 2026-12-10

P1：常驻工作区（纯 Linux、无图形界面）的数据模型。

两张表分工：

| 表 | 谁 | 内容 |
|---|---|---|
| `agent_host` | 运维/调度 | 工作机注册、容量、心跳、状态（healthy/draining/offline） |
| `agent_workspace` | 用户 | 一个会员一个工作区：所在主机、容器标识、规格、最后活跃时间 |

为什么不在主项目进程内跑容器：用户指令要求**工作负载与主项目物理隔离**，
扩展机器用独立云服务器（独立安全组、独立内核参数），主项目只通过内网
HTTPS + 每机 token 调 daemon。

幂等：`CREATE TABLE IF NOT EXISTS`。
down_revision 指向**当前唯一 head** `z9b0c1d2e3f4`（经
`internal/migration/graph_guard.py` 确认迁移图健康、单 head）。
"""

from alembic import op


revision = "za0b1c2d3e4f5"
down_revision = "z9b0c1d2e3f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 工作机：一台专用云服务器（跑 agent-host daemon + 用户容器）
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_host (
            id UUID NOT NULL DEFAULT uuid_generate_v4(),
            name VARCHAR(64) NOT NULL DEFAULT '',
            endpoint VARCHAR(255) NOT NULL DEFAULT '',
            region VARCHAR(32) NOT NULL DEFAULT '',
            auth_token TEXT NOT NULL DEFAULT '',
            max_containers INTEGER NOT NULL DEFAULT 12,
            container_count INTEGER NOT NULL DEFAULT 0,
            status VARCHAR(16) NOT NULL DEFAULT 'healthy',
            last_heartbeat_at TIMESTAMP NULL,
            enabled BOOLEAN NOT NULL DEFAULT true,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
            CONSTRAINT pk_agent_host_id PRIMARY KEY (id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS agent_host_status_idx ON agent_host (status)
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS agent_host_endpoint_unique_idx
        ON agent_host (endpoint)
        """
    )

    # 工作区：一个会员的常驻容器 + 持久卷
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_workspace (
            id UUID NOT NULL DEFAULT uuid_generate_v4(),
            account_id UUID NOT NULL,
            host_id UUID NULL,
            container_id VARCHAR(128) NOT NULL DEFAULT '',
            container_name VARCHAR(128) NOT NULL DEFAULT '',
            status VARCHAR(16) NOT NULL DEFAULT 'provisioning',
            vcpu INTEGER NOT NULL DEFAULT 1,
            mem_mb INTEGER NOT NULL DEFAULT 1024,
            disk_gb INTEGER NOT NULL DEFAULT 10,
            workdir VARCHAR(64) NOT NULL DEFAULT '/work',
            last_active_at TIMESTAMP NULL,
            last_error VARCHAR(512) NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
            CONSTRAINT pk_agent_workspace_id PRIMARY KEY (id)
        )
        """
    )
    # 一个会员一个工作区（不开放多开）
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS agent_workspace_account_unique_idx
        ON agent_workspace (account_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS agent_workspace_host_idx
        ON agent_workspace (host_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS agent_workspace_status_idx
        ON agent_workspace (status)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS agent_workspace")
    op.execute("DROP TABLE IF EXISTS agent_host")
