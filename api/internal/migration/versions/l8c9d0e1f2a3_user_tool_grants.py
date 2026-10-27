"""add user_tool_grant (用户级「以后不再询问」工具授权)

Revision ID: l8c9d0e1f2a3
Revises: b1e2f3a4c5d6
Create Date: 2026-10-26

背景：审批卡此前只能「这次同意」；用户希望勾选一次后同类操作直接通过，
并在对话里说「这种事以后直接做」也能生效。本表按 (账号, 工具) 持久化授权；
资金/凭据/不可逆/管理员强制确认的工具由 ActionReviewService 拒绝写入。
"""
from alembic import op
import sqlalchemy as sa

revision = "l8c9d0e1f2a3"
down_revision = "b1e2f3a4c5d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_tool_grant",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("tool_name", sa.String(length=128), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("consequence", sa.String(length=32), nullable=False, server_default=sa.text("'unknown'::character varying")),
        sa.Column("source", sa.String(length=32), nullable=False, server_default=sa.text("'card'::character varying")),
        sa.Column("reason", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(
            ["account_id"], ["account.id"], name="fk_user_tool_grant_account_id_account"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_tool_grant_id"),
        sa.UniqueConstraint(
            "account_id", "tool_name", name="uq_user_tool_grant_account_tool"
        ),
    )
    op.create_index("user_tool_grant_account_idx", "user_tool_grant", ["account_id"])


def downgrade() -> None:
    op.drop_index("user_tool_grant_account_idx", table_name="user_tool_grant")
    op.drop_table("user_tool_grant")
