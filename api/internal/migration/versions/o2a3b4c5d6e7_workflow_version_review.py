"""add workflow_version review fields (组件版本管理员审批)

Revision ID: o2a3b4c5d6e7
Revises: n1f2a3b4c5d6
Create Date: 2026-10-28

背景：工作流降为组件后，用户发布的新版本不能直接生效，必须由管理员审批。
本迁移给 workflow_version 增加审批状态/审批人/时间/意见；历史版本默认 approved。
"""
from alembic import op
import sqlalchemy as sa

revision = "o2a3b4c5d6e7"
down_revision = "n1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workflow_version",
        sa.Column(
            "review_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'approved'::character varying"),
        ),
    )
    op.add_column(
        "workflow_version",
        sa.Column("reviewed_by", sa.UUID(), nullable=True),
    )
    op.add_column(
        "workflow_version",
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "workflow_version",
        sa.Column(
            "review_comment",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''::text"),
        ),
    )


def downgrade() -> None:
    op.drop_column("workflow_version", "review_comment")
    op.drop_column("workflow_version", "reviewed_at")
    op.drop_column("workflow_version", "reviewed_by")
    op.drop_column("workflow_version", "review_status")
