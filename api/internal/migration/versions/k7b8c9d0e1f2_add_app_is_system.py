"""add app.is_system (系统内置应用保护标记)

Revision ID: k7b8c9d0e1f2
Revises: j6a7b8c9d0e1
Create Date: 2026-10-23

背景：首页助手「小钰」在 app 表里有一条身份锚点记录（会话与定时任务的归属
载体）。它在 admin 应用管理中可见，但此前没有任何标记，管理员容易当成普通
应用误改/误删（删除会直接断掉首页助手链路）。本迁移：
1. app 增加 is_system 布尔列（默认 false）；
2. 把名称为「小钰」的锚点应用标记为系统内置。
"""
from alembic import op
import sqlalchemy as sa

revision = "k7b8c9d0e1f2"
down_revision = "j6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app",
        sa.Column(
            "is_system",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    # 首页助手锚点应用（resolver 按名称「小钰」解析）
    op.execute(
        "UPDATE app SET is_system = true WHERE name = '小钰'"
    )


def downgrade() -> None:
    op.drop_column("app", "is_system")
