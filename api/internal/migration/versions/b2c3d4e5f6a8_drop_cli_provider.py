"""下线 CLI 工具来源板块（source_type=cli）

背景（2026-12-04 决策）：CLI 板块是「把命令行包成工具」的第二套机制，与
builtin 工具 / MCP / API 工具能力重叠；实测零调用（`message_agent_thought.tool`
无任何 cli 工具记录、`tool_usage_daily` 中 source_type=cli 为 0 行）、零用户入口，
`bailian_model_catalog` 包装的 `bl` 命令也已由 Python 服务直调。

本迁移清理：
1. `cli_tool` / `cli_provider` 两表（外键先于主表删除）；
2. RBAC 权限点 `cli:read/create/update/delete` 及其角色绑定（「只增不删」残留）；
3. 公共 AI 配置中的 `cli_tool` feature 行（计费开关已无消费方）；
4. `mcp_provider.tool_schema` 列（仅 CLI 的 protocol=raw 通道使用）。

Revision ID: b2c3d4e5f6a8
Revises: 582c309bdee5
"""

from alembic import op

revision = "b2c3d4e5f6a8"
down_revision = "582c309bdee5"
branch_labels = None
depends_on = None

_CLI_PERMISSIONS = ("cli:read", "cli:create", "cli:update", "cli:delete")


def upgrade() -> None:
    # 1) 表：先删子表（cli_tool 有 provider_id 外键）
    op.execute("DROP TABLE IF EXISTS cli_tool")
    op.execute("DROP TABLE IF EXISTS cli_provider")

    # 2) RBAC：删除权限点与角色绑定（initialize_defaults 只增不删，必须显式清理）
    op.execute(
        "DELETE FROM role_permission WHERE permission_id IN "
        "(SELECT id FROM permission WHERE code IN "
        "('cli:read', 'cli:create', 'cli:update', 'cli:delete'))"
    )
    op.execute(
        "DELETE FROM permission WHERE code IN "
        "('cli:read', 'cli:create', 'cli:update', 'cli:delete')"
    )

    # 3) 计费 feature 开关（无消费方）
    op.execute("DELETE FROM public_ai_feature_config WHERE feature_key = 'cli_tool'")

    # 4) 工具资源行（若曾有管理员为 CLI 定价）
    op.execute("DELETE FROM model_pool_config WHERE model_type = 'cli'")

    # 5) MCP 的 CLI 声明列（protocol=raw 通道已删）
    op.execute("ALTER TABLE mcp_provider DROP COLUMN IF EXISTS tool_schema")


def downgrade() -> None:
    # 表结构与权限点不恢复（数据已无业务含义）；只恢复 mcp_provider 列以便回滚读取
    op.execute(
        "ALTER TABLE mcp_provider "
        "ADD COLUMN IF NOT EXISTS tool_schema JSONB NOT NULL DEFAULT '{}'::jsonb"
    )
