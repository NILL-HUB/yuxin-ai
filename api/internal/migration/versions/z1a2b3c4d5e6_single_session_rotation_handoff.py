"""单会话长期使用：会话轮换交接字段与消息归属索引

Revision ID: z1a2b3c4d5e6
Revises: y2d3e4f5a6b7

- conversation.previous_conversation_id：自动轮换后指回上一条会话，便于「上次聊到哪」追溯。
- conversation.handoff_summary：轮换时带入上一会话的最新段摘要（有界），避免新会话失忆。
- message(created_by, created_at DESC)：最近会话列表按账号+时间排序，避免全表扫描。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "z1a2b3c4d5e6"
down_revision = "y2d3e4f5a6b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "conversation",
        sa.Column("previous_conversation_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "conversation",
        sa.Column(
            "handoff_summary",
            sa.Text(),
            server_default=sa.text("''::text"),
            nullable=False,
        ),
    )
    op.create_index(
        "conversation_previous_conversation_idx",
        "conversation",
        ["previous_conversation_id"],
    )
    op.create_index(
        "message_created_by_created_at_idx",
        "message",
        ["created_by", sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("message_created_by_created_at_idx", table_name="message")
    op.drop_index(
        "conversation_previous_conversation_idx", table_name="conversation"
    )
    op.drop_column("conversation", "handoff_summary")
    op.drop_column("conversation", "previous_conversation_id")
