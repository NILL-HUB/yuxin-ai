"""add tool_confirmation suspend fields (conversation / message / expires_at)

审批中心与挂起-复活（P1）的上下文扩展：
- conversation_id / message_id：确认来源（可空，推送深链不依赖它）；
- expires_at：兜底取消期限，到期仍 pending 的记录由定时任务置为 cancelled
  （用户明确要求：绝不"超时自动继续"，只可能超时取消）。

设计：docs/superpowers/specs/2026-10-03-mobile-remote-control-multi-device-design.md §4.6
计划：docs/superpowers/plans/2026-10-04-approval-center-stage1.md

Revision ID: f5a6b7c8d9e0
Revises: e1f2a3b4c5d6
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "f5a6b7c8d9e0"
down_revision = "e1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tool_confirmation", sa.Column("conversation_id", UUID(), nullable=True))
    op.add_column("tool_confirmation", sa.Column("message_id", UUID(), nullable=True))
    op.add_column("tool_confirmation", sa.Column("expires_at", sa.DateTime(), nullable=True))
    op.create_index(
        "tool_confirmation_status_expires_idx",
        "tool_confirmation",
        ["status", "expires_at"],
        unique=False,
    )


def downgrade():
    op.drop_index("tool_confirmation_status_expires_idx", table_name="tool_confirmation")
    op.drop_column("tool_confirmation", "expires_at")
    op.drop_column("tool_confirmation", "message_id")
    op.drop_column("tool_confirmation", "conversation_id")
