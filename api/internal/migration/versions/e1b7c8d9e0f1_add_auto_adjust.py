"""add proactivity_auto_adjust (智能调节开关)

Revision ID: e1b7c8d9e0f1
Revises: d1a6b7c8d9e0
Create Date: 2026-10-21

背景：静默时段与主动性档位目前需要用户手动维护。用户希望默认由小钰
根据活跃时段自动调整（默认开启），也可关闭后固定手动配置。
"""
from alembic import op
import sqlalchemy as sa

revision = "e1b7c8d9e0f1"
down_revision = "d1a6b7c8d9e0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "account_setting",
        sa.Column(
            "proactivity_auto_adjust",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("account_setting", "proactivity_auto_adjust")
