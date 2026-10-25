"""workflow.is_system: 系统内置工作流保护

Revision ID: w7e8f9a0b1c2
Revises: v6d7e8f9a0b1
Create Date: 2026-10-26

与 app.is_system 对齐：系统内置工作流禁止管理员删除/下架/回滚。
解除保护只允许 super_admin + 必填原因 + 审计（`PUT /admin/workflows/<id>/system-protection`）。
"""
from alembic import op
import sqlalchemy as sa

revision = "w7e8f9a0b1c2"
down_revision = "v6d7e8f9a0b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workflow",
        sa.Column(
            "is_system",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("workflow", "is_system")
