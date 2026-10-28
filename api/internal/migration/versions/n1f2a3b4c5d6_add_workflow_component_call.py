"""add workflow_component_call (工作流组件调用统计)

Revision ID: n1f2a3b4c5d6
Revises: m9d0e1f2a3b4
Create Date: 2026-10-28

背景：工作流降为组件层后，需要回答「组件是否被 App/小钰真实调用」，
用于 30 天去留决策与管理端组件目录统计。只记录调用结果/耗时，不落输入输出。
"""
from alembic import op
import sqlalchemy as sa

revision = "n1f2a3b4c5d6"
down_revision = "m9d0e1f2a3b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workflow_component_call",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("workflow_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("account_id", sa.UUID(), nullable=True),
        sa.Column("app_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'succeeded'::character varying")),
        sa.Column("error_code", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.PrimaryKeyConstraint("id", name="pk_workflow_component_call_id"),
    )
    op.create_index(
        "workflow_component_call_workflow_created_idx",
        "workflow_component_call",
        ["workflow_id", "created_at"],
    )
    op.create_index(
        "workflow_component_call_created_idx",
        "workflow_component_call",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("workflow_component_call_created_idx", table_name="workflow_component_call")
    op.drop_index(
        "workflow_component_call_workflow_created_idx",
        table_name="workflow_component_call",
    )
    op.drop_table("workflow_component_call")
