"""短信审批通道：account.sms_notify_enabled + tool_confirmation.sms_notified_at

- account.sms_notify_enabled：短信通知开关（审批页可关，默认开启）
- tool_confirmation.sms_notified_at：短信发送时间（24h 频控锚点 + 审计）

Revision ID: f0583cd191b8
Revises: f0b1c2d3e4f5
Create Date: 2026-10-14
"""
from alembic import op
import sqlalchemy as sa

revision = "f0583cd191b8"
down_revision = "f0b1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "account",
        sa.Column(
            "sms_notify_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )
    op.add_column(
        "tool_confirmation",
        sa.Column("sms_notified_at", sa.DateTime(), nullable=True),
    )


def downgrade():
    op.drop_column("tool_confirmation", "sms_notified_at")
    op.drop_column("account", "sms_notify_enabled")
