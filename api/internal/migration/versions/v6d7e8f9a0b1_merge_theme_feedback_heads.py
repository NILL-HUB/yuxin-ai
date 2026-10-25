"""merge admin theme and message feedback score heads

Revision ID: v6d7e8f9a0b1
Revises: h1a2b3c4d5e6, u5c6d7e8f9a0
Create Date: 2026-10-25

两个并行迁移都以 t4b5c6d7e8f9 为父节点：
- h1a2b3c4d5e6: admin_user.theme（管理员主题）
- u5c6d7e8f9a0: message_feedback.score（1-5 星评价）

API 启动时 `alembic upgrade head` 要求单 head；本迁移只做图收敛，不产生 DDL。
"""
from alembic import op

revision = "v6d7e8f9a0b1"
down_revision = ("h1a2b3c4d5e6", "u5c6d7e8f9a0")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
