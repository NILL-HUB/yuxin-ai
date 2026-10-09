"""add tool_confirmation resume_context

审批挂起-复活（阶段 2）轨道：
- resume_context JSONB：{suspended, thread_id, user_query}
  suspended 由挂起实现置 True；复活分发器仅在开关开启且 suspended 时触发（双保险，
  避免与现有"阻塞等待"行为叠加造成工具重复执行）。

计划：docs/superpowers/plans/2026-10-04-approval-center-stage1.md

Revision ID: 0f1e2d3c4b5a
Revises: b7e3f1a9c4d2
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0f1e2d3c4b5a"
down_revision = "b7e3f1a9c4d2"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tool_confirmation", sa.Column("resume_context", JSONB(), nullable=True))


def downgrade():
    op.drop_column("tool_confirmation", "resume_context")
