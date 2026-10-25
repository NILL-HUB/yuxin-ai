"""add theme to admin_user

Revision ID: h1a2b3c4d5e6
Revises: t4b5c6d7e8f9
Create Date: 2026-10-25

管理员主题跨设备跟随：admin_user.theme 与用户账号主题（account_setting.theme）
分开存储，互不影响。白名单见 internal/core/theme.py。
"""
from alembic import op
import sqlalchemy as sa

revision = 'h1a2b3c4d5e6'
down_revision = 't4b5c6d7e8f9'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('admin_user', sa.Column('theme', sa.String(length=32), nullable=True))


def downgrade():
    op.drop_column('admin_user', 'theme')
