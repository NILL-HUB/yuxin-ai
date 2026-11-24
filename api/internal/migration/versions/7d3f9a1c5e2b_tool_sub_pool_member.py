"""工具子池：新增 tool_sub_pool_member 并建立「本地工具集」种子

背景（2026-11-24 实测 I-010）：工具侧没有池归属，云端会话（execution_target=cloud）
照样装配本机类工具（os_terminal/os_file_task/computer_action 等），模型会误选 →
「这一步需要在你的电脑上执行」→ 整轮停摆。Agent 侧早有 sub_pool_definition 子池
机制，工具侧从未接入。本迁移补上工具↔子池绑定，并播种「本地工具集」子池：

- pool_type='tool'、name='local_device'：需要用户设备执行的工具集合；
- 云端装配时按「不含 local_device 子池」取工具（见 AppRuntimeService）。

Revision ID: 7d3f9a1c5e2b
Revises: 06497bce2b9b
Create Date: 2026-11-24
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "7d3f9a1c5e2b"
down_revision = "06497bce2b9b"
branch_labels = None
depends_on = None

# 需要用户设备执行的工具清单与池定义：**单一权威**在
# `internal/entity/tool_pool_entity.py`（启动自愈 ToolSubPoolService.ensure_local_device_pool
# 复用同一常量，避免迁移与启动补齐两份名单漂移 —— 2026-11-24 I-010）。
from internal.entity.tool_pool_entity import (  # noqa: E402
    LOCAL_DEVICE_POOL,
    LOCAL_DEVICE_TOOL_NAMES as LOCAL_DEVICE_TOOLS,
)


def upgrade() -> None:
    op.create_table(
        "tool_sub_pool_member",
        sa.Column(
            "id",
            postgresql.UUID(),
            nullable=False,
            server_default=sa.text("uuid_generate_v4()"),
        ),
        sa.Column("sub_pool_id", postgresql.UUID(), nullable=False),
        sa.Column(
            "tool_kind",
            sa.String(32),
            nullable=False,
            server_default=sa.text("'builtin'::character varying"),
        ),
        sa.Column("tool_name", sa.String(255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tool_sub_pool_member_id"),
        sa.ForeignKeyConstraint(
            ["sub_pool_id"],
            ["sub_pool_definition.id"],
            name="fk_tool_sub_pool_member_sub_pool_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "sub_pool_id", "tool_kind", "tool_name", name="uq_tool_sub_pool_member_binding"
        ),
    )
    op.create_index(
        "tool_sub_pool_member_tool_idx", "tool_sub_pool_member", ["tool_kind", "tool_name"]
    )

    # 种子：本地工具集子池（幂等：ON CONFLICT 跳过，重复执行/多环境安全）
    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            INSERT INTO sub_pool_definition
                (id, pool_type, name, label, description, visible_to_user,
                 default_capabilities, task_keywords, is_system, sort_order, enabled)
            VALUES
                (uuid_generate_v4(), 'tool', :pool_name, :pool_label,
                 :pool_desc,
                 :visible_to_user, '[]'::jsonb, '[]'::jsonb, :is_system, 0, true)
            ON CONFLICT (pool_type, name) DO NOTHING
            """
        ),
        {
            "pool_name": LOCAL_DEVICE_POOL["name"],
            "pool_label": LOCAL_DEVICE_POOL["label"],
            "pool_desc": LOCAL_DEVICE_POOL["description"],
            "visible_to_user": LOCAL_DEVICE_POOL["visible_to_user"],
            "is_system": LOCAL_DEVICE_POOL["is_system"],
        },
    )
    bind.execute(
        sa.text(
            """
            INSERT INTO tool_sub_pool_member (sub_pool_id, tool_kind, tool_name)
            SELECT sp.id, 'builtin', t.tool_name
            FROM sub_pool_definition sp
            CROSS JOIN (SELECT unnest(:tools) AS tool_name) t
            WHERE sp.pool_type = 'tool' AND sp.name = 'local_device'
            ON CONFLICT (sub_pool_id, tool_kind, tool_name) DO NOTHING
            """
        ),
        {"tools": list(LOCAL_DEVICE_TOOLS)},
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "DELETE FROM sub_pool_definition WHERE pool_type = 'tool' AND name = 'local_device'"
        )
    )
    op.drop_index("tool_sub_pool_member_tool_idx", table_name="tool_sub_pool_member")
    op.drop_table("tool_sub_pool_member")
