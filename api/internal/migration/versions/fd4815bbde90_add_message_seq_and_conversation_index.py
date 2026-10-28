"""add conversation.message_seq and message recent index

Revision ID: fd4815bbde90
Revises: o2a3b4c5d6e7
Create Date: 2026-10-29

长会话上下文治理 P0：用计数器替代每轮 ``COUNT(*)``，并给「最近 N 条消息」
查询补复合部分索引，避免会话越长排序代价越高。
"""
from alembic import op
import sqlalchemy as sa

revision = "fd4815bbde90"
down_revision = "o2a3b4c5d6e7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "conversation",
        sa.Column(
            "message_seq",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
            comment="消息计数缓存（替代每轮 COUNT(*)）",
        ),
    )
    # 一次性回填；运行时由消息创建路径自增，未覆盖的入口回退 COUNT 并回填。
    op.execute(
        """
        UPDATE conversation AS c
        SET message_seq = COALESCE(m.cnt, 0)
        FROM (
            SELECT conversation_id, COUNT(*) AS cnt
            FROM message
            WHERE is_deleted = false
            GROUP BY conversation_id
        ) AS m
        WHERE c.id = m.conversation_id
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS message_conversation_created_idx
        ON message (conversation_id, created_at DESC)
        WHERE is_deleted = false
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS message_conversation_created_idx")
    op.drop_column("conversation", "message_seq")
