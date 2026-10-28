"""add message.context_ledger

Revision ID: ab788c224f78
Revises: fd4815bbde90
Create Date: 2026-10-29

每轮上下文账本：记录各层 token、裁剪/折叠/压缩动作，便于事后定位
「哪一轮、哪一层爆的」。可空，采样写入。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "ab788c224f78"
down_revision = "fd4815bbde90"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "message",
        sa.Column("context_ledger", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("message", "context_ledger")
