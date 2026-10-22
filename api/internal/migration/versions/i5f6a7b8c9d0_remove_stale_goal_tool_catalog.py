"""remove stale goal_tool builtin catalog rows

Revision ID: i5f6a7b8c9d0
Revises: h4e5f6a7b8c9
Create Date: 2026-10-22

背景：`goal_tool` 是**按账号工厂**（`create_goal_tools(account_id=...)`），
由 `assistant_agent_service` 在运行时手动挂载；它不兼容
`builtin_provider_manager` 的「模块级同名函数」加载协议。历史上的
`providers.yaml` / `positions.yaml` / 工具 YAML 与 DB 镜像行属于旧目录式注册残留：
每次启动都会因 `dynamic_import` 失败跳过该 provider 并刷错误日志；而
`BuiltinToolSyncService` 是**只增不删**的 upsert，仅删 YAML 不会清理既有 DB 行。
本迁移删除 `source='catalog'` 的 `goal_tool` provider（FK 级联删除其 tool 行）；
代码工厂与运行时挂载保留。
"""
from alembic import op
import sqlalchemy as sa

revision = "i5f6a7b8c9d0"
down_revision = "h4e5f6a7b8c9"
branch_labels = None
depends_on = None

PROVIDER_NAME = "goal_tool"


def upgrade() -> None:
    # builtin_tool.provider_id 外键为 ON DELETE CASCADE，删除 provider 即清理其 tool 行。
    # 只删 source='catalog' 的目录行：管理员若自建了同名 custom provider，不动它。
    op.execute(
        sa.text(
            "DELETE FROM builtin_tool_provider "
            "WHERE name = :name AND source = 'catalog'"
        ).bindparams(name=PROVIDER_NAME)
    )


def downgrade() -> None:
    # 不恢复：目录式注册本身不可用（工厂式工具没有模块级函数），恢复只会重新引入
    # 启动告警；goal 能力由 assistant_agent_service 的 create_goal_tools 手动挂载保留。
    pass
