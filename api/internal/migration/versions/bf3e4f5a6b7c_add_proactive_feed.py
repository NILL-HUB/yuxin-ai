"""add proactive_feed (N1 动态流 + 信任账本)

Revision ID: bf3e4f5a6b7c
Revises: ac2d3e4f5a6b
Create Date: 2026-10-21

背景：Agent 主动产出此前只有三类落点（独立会话 / 站内通知 / 系统推送），
没有统一的「小钰今天做了什么」着陆面，也没有用户反馈回流。
本迁移新建 proactive_feed：默认静默收件箱，每条带「为什么找你」，
用户反馈写入记忆层（信任账本）。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "bf3e4f5a6b7c"
down_revision = "ac2d3e4f5a6b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "proactive_feed",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("owner_account_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False, server_default=sa.text("'system'::character varying")),
        sa.Column("title", sa.String(length=255), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("summary", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("reason", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("source_type", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("source_id", sa.String(length=255), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("priority", sa.String(length=16), nullable=False, server_default=sa.text("'normal'::character varying")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'unread'::character varying")),
        sa.Column("feedback", sa.String(length=32), nullable=True),
        sa.Column("feedback_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(["owner_account_id"], ["account.id"]),
        sa.PrimaryKeyConstraint("id", name="pk_proactive_feed_id"),
        sa.UniqueConstraint(
            "owner_account_id", "source_type", "source_id", name="uq_proactive_feed_source"
        ),
    )
    op.create_index(
        "proactive_feed_owner_created_idx",
        "proactive_feed",
        ["owner_account_id", "created_at"],
    )
    op.create_index(
        "proactive_feed_owner_status_idx",
        "proactive_feed",
        ["owner_account_id", "status"],
    )
    op.create_index(
        "proactive_feed_owner_account_id_idx",
        "proactive_feed",
        ["owner_account_id"],
    )


def downgrade() -> None:
    op.drop_index("proactive_feed_owner_account_id_idx", table_name="proactive_feed")
    op.drop_index("proactive_feed_owner_status_idx", table_name="proactive_feed")
    op.drop_index("proactive_feed_owner_created_idx", table_name="proactive_feed")
    op.drop_table("proactive_feed")
