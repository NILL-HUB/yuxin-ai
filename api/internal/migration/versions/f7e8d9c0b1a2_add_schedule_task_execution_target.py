"""add desktop_device_id to schedule_task

Revision ID: f7e8d9c0b1a2
Revises: ce25023b57e8
Create Date: 2026-11-01

定时任务需要显式执行位置：NULL=云端（默认），非空=指定桌面设备。
没有该列时，定时任务只能靠工具层隐式默认设备，违反「云端归云端、设备归设备」。
"""
from alembic import op
import sqlalchemy as sa

revision = "f7e8d9c0b1a2"
down_revision = "ce25023b57e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "schedule_task",
        sa.Column("desktop_device_id", sa.String(length=128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("schedule_task", "desktop_device_id")
