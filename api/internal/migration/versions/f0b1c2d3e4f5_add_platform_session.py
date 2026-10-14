"""add platform_session

内容平台登录态（按「账号 × 平台」唯一）：小红书/抖音的「自己账号作品」与「发布」都要
登录态，公开内容免登录可解析。登录态由桌面端内置浏览器（persist 分区）采集，加密落库，
后续任务在用户电脑上带登录态执行。见 docs/superpowers/plans/2026-10-14-xhs-chain-and-local-kb.md §A1。

Revision ID: f0b1c2d3e4f5
Revises: e9a0b1c2d3f4
Create Date: 2026-10-14
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "f0b1c2d3e4f5"
down_revision = "e9a0b1c2d3f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_session",
        sa.Column(
            "id",
            postgresql.UUID(),
            nullable=False,
            server_default=sa.text("uuid_generate_v4()"),
        ),
        sa.Column("owner_account_id", postgresql.UUID(), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'active'::character varying"),
        ),
        sa.Column(
            "storage_state_encrypted",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''::text"),
        ),
        sa.Column(
            "device_id",
            sa.String(length=128),
            nullable=False,
            server_default=sa.text("''::character varying"),
        ),
        sa.Column("last_verified_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_account_id"], ["account.id"], name="platform_session_owner_account_id_fkey"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_platform_session_id"),
        sa.UniqueConstraint(
            "owner_account_id", "platform", name="platform_session_owner_platform_uniq"
        ),
    )
    op.create_index("platform_session_owner_idx", "platform_session", ["owner_account_id"])
    op.create_index("platform_session_status_idx", "platform_session", ["status"])


def downgrade() -> None:
    op.drop_index("platform_session_status_idx", table_name="platform_session")
    op.drop_index("platform_session_owner_idx", table_name="platform_session")
    op.drop_table("platform_session")
