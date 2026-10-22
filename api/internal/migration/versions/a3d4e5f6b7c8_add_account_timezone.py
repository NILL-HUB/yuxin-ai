"""add account_setting.timezone (P2-11 时区支持)

Revision ID: a3d4e5f6b7c8
Revises: f2c8d9e0f1a2
Create Date: 2026-10-22

背景：静默时段此前按服务器本地时间解释，多时区用户会有偏差。
改为账号级时区（IANA 名称），默认 Asia/Shanghai。
"""
from alembic import op
import sqlalchemy as sa

revision = "a3d4e5f6b7c8"
down_revision = "f2c8d9e0f1a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "account_setting",
        sa.Column(
            "timezone",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'Asia/Shanghai'::character varying"),
        ),
    )


def downgrade() -> None:
    op.drop_column("account_setting", "timezone")
