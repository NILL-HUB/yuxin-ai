"""add qr image to platform_session

登录二维码镜像：桌面端把登录窗口里的二维码截图上报，前端在对话内的动作卡上直接展示让用户扫，
登录成功/窗口关闭即清空。存 data URL 文本（一次扫码的临时图，不走对象存储）。

Revision ID: cfe4b25bbd97
Revises: f0583cd191b8
Create Date: 2026-10-14
"""

from alembic import op
import sqlalchemy as sa

revision = "cfe4b25bbd97"
down_revision = "f0583cd191b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "platform_session",
        sa.Column("qr_image", sa.Text(), nullable=False, server_default=sa.text("''::text")),
    )
    op.add_column("platform_session", sa.Column("qr_updated_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("platform_session", "qr_updated_at")
    op.drop_column("platform_session", "qr_image")
