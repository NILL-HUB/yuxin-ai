"""add proactivity_level to account_setting (N2 主动性档位)

Revision ID: c9f5a6b7c8d9
Revises: bf3e4f5a6b7c
Create Date: 2026-10-21

背景：主动性此前只有「定时任务开/关」二元状态。N2 引入用户级三档：
results_only（默认，只报结果）/ opportunities（发现机会也说）/
autonomous（觉得该做就做，预执行）。档位存账号设置，跨设备一致。
"""
from alembic import op
import sqlalchemy as sa

revision = "c9f5a6b7c8d9"
down_revision = "bf3e4f5a6b7c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "account_setting",
        sa.Column(
            "proactivity_level",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'results_only'::character varying"),
        ),
    )


def downgrade() -> None:
    op.drop_column("account_setting", "proactivity_level")
