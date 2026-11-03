"""proactive attention fields

Revision ID: w3c4d5e6f7a8
Revises: w2b3c4d5e6f7
Create Date: 2026-11-03

给主动动态增加注意力排序字段：
- requires_action：是否需要人处理（confirm/execute/显式 requires_action）
- attention_rank：3 待人 / 2 实时提醒 / 1 普通动态 / 0 影子
"""
from alembic import op
import sqlalchemy as sa

revision = "w3c4d5e6f7a8"
down_revision = "w2b3c4d5e6f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "proactive_feed",
        sa.Column("requires_action", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "proactive_feed",
        sa.Column("attention_rank", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.create_index(
        "proactive_feed_owner_status_action_created_idx",
        "proactive_feed",
        ["owner_account_id", "status", "requires_action", "created_at"],
    )
    op.create_index(
        "proactive_feed_owner_attention_created_idx",
        "proactive_feed",
        ["owner_account_id", "attention_rank", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("proactive_feed_owner_attention_created_idx", table_name="proactive_feed")
    op.drop_index("proactive_feed_owner_status_action_created_idx", table_name="proactive_feed")
    op.drop_column("proactive_feed", "attention_rank")
    op.drop_column("proactive_feed", "requires_action")
