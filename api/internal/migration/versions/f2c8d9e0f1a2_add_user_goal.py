"""add user_goal (P1-7 长期目标)

Revision ID: f2c8d9e0f1a2
Revises: e1b7c8d9e0f1
Create Date: 2026-10-22

背景：主动式判断需要「用户长期目标」作为锚点（提醒的合法性来自目标）。
会话内 todo 是 Redis 短生命周期，无法跨会话追踪，故新增 DB 表。
"""
from alembic import op
import sqlalchemy as sa

revision = "f2c8d9e0f1a2"
down_revision = "e1b7c8d9e0f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_goal",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'active'::character varying"),
        ),
        sa.Column("target_date", sa.Date(), nullable=True),
        sa.Column("last_progress_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(["account_id"], ["account.id"], name="fk_user_goal_account_id_account"),
        sa.PrimaryKeyConstraint("id", name="pk_user_goal_id"),
    )
    op.create_index("user_goal_account_status_idx", "user_goal", ["account_id", "status"])
    op.create_index("user_goal_account_progress_idx", "user_goal", ["account_id", "last_progress_at"])


def downgrade() -> None:
    op.drop_index("user_goal_account_progress_idx", table_name="user_goal")
    op.drop_index("user_goal_account_status_idx", table_name="user_goal")
    op.drop_table("user_goal")
