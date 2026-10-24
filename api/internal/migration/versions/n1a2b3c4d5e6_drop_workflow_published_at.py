"""drop write-only workflow.published_at

Revision ID: n1a2b3c4d5e6
Revises: m9e0f1a2b3c4
Create Date: 2026-10-24

`workflow.published_at` 在发布/回滚时写入，但全仓没有任何读取点（前端类型也未展示）。
工作流广场下线后，它既不参与排序也不参与展示，属于只写不读字段。本迁移删除该列。
"""
from alembic import op
import sqlalchemy as sa

revision = "n1a2b3c4d5e6"
down_revision = "m9e0f1a2b3c4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("workflow", "published_at")


def downgrade() -> None:
    op.add_column(
        "workflow",
        sa.Column("published_at", sa.DateTime(), nullable=True),
    )
