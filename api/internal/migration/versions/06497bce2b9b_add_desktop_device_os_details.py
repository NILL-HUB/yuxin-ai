"""desktop_device 增加系统/架构/客户端版本明细

设备列表此前只有 `platform=win32` 这类 Node 原始值，用户看到「win32」会以为是
32 位系统，也无法知道是 Windows 10 还是 11。桌面端注册时补充上报
os_name / os_version / arch / client_version，展示层据此显示
「Windows 11 25H2 · x64 · v0.1.50」。

Revision ID: 06497bce2b9b
Revises: f3c4d5e6a7b8
Create Date: 2026-11-24
"""
from alembic import op
import sqlalchemy as sa

revision = "06497bce2b9b"
down_revision = "f3c4d5e6a7b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "desktop_device",
        sa.Column("os_name", sa.String(64), nullable=False, server_default=""),
    )
    op.add_column(
        "desktop_device",
        sa.Column("os_version", sa.String(64), nullable=False, server_default=""),
    )
    op.add_column(
        "desktop_device",
        sa.Column("arch", sa.String(32), nullable=False, server_default=""),
    )
    op.add_column(
        "desktop_device",
        sa.Column("client_version", sa.String(32), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("desktop_device", "client_version")
    op.drop_column("desktop_device", "arch")
    op.drop_column("desktop_device", "os_version")
    op.drop_column("desktop_device", "os_name")
