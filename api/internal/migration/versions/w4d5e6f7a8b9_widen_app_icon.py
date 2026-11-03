"""widen app icon to text

Revision ID: w4d5e6f7a8b9
Revises: w3c4d5e6f7a8
Create Date: 2026-11-04

自动建应用生成的图标是带签名的 COS URL（通常 300+ 字符），
`app.icon varchar(255)` 会直接抛 StringDataRightTruncation，导致
「一句话建应用」任务失败但对话仍回复成功。图标 URL 长度不受控，
字段改为 TEXT。
"""
from alembic import op
import sqlalchemy as sa

revision = "w4d5e6f7a8b9"
down_revision = "w3c4d5e6f7a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "app",
        "icon",
        existing_type=sa.String(length=255),
        type_=sa.Text(),
        existing_nullable=False,
        existing_server_default=sa.text("''::character varying"),
    )


def downgrade() -> None:
    # 降级时截断超长图标，避免 varchar(255) 回填失败。
    op.alter_column(
        "app",
        "icon",
        existing_type=sa.Text(),
        type_=sa.String(length=255),
        existing_nullable=False,
        existing_server_default=sa.text("''"),
        postgresql_using="left(icon, 255)",
    )
