"""add user-adjustable quiet hours (N2 静默时段可调)

Revision ID: d1a6b7c8d9e0
Revises: c9f5a6b7c8d9
Create Date: 2026-10-21

背景：静默时段原为硬编码 22:00-08:00，夜间工作者会被误挡。
改为账号级配置（两个小时整数），start == end 表示不启用静默。
"""
from alembic import op
import sqlalchemy as sa

revision = "d1a6b7c8d9e0"
down_revision = "c9f5a6b7c8d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "account_setting",
        sa.Column(
            "proactivity_quiet_start",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("22"),
        ),
    )
    op.add_column(
        "account_setting",
        sa.Column(
            "proactivity_quiet_end",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("8"),
        ),
    )


def downgrade() -> None:
    op.drop_column("account_setting", "proactivity_quiet_end")
    op.drop_column("account_setting", "proactivity_quiet_start")
