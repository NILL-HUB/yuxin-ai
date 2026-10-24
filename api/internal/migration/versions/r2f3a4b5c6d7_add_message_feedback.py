"""message feedback: user thumbs up/down per answer

Revision ID: r2f3a4b5c6d7
Revises: q1a2b3c4d5e6
Create Date: 2026-10-24

质量信号 P1：终端用户对单条回答的显式反馈。
- 与 `routing_quality_feedback`（管理员对路由打分）职责分离；
- `(account_id, message_id)` 唯一：同一用户改评覆盖同一行；
- 反馈只作为「待验证假设」回填 task_episode，不直接修改配置。

设计：docs/superpowers/plans/2026-10-24-quality-feedback-and-attribution-p1.md
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "r2f3a4b5c6d7"
down_revision = "q1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "message_feedback",
        sa.Column("id", UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("account_id", UUID(), nullable=False),
        sa.Column("app_id", UUID(), nullable=True),
        sa.Column("conversation_id", UUID(), nullable=False),
        sa.Column("message_id", UUID(), nullable=False),
        sa.Column("rating", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=False, server_default=sa.text("''")),
        sa.Column("comment", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "source",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'message_actions'"),
        ),
        sa.Column("extra", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.PrimaryKeyConstraint("id", name="pk_message_feedback_id"),
    )
    op.create_index(
        "message_feedback_account_message_uniq",
        "message_feedback",
        ["account_id", "message_id"],
        unique=True,
    )
    op.create_index(
        "message_feedback_conversation_idx", "message_feedback", ["conversation_id"]
    )
    op.create_index(
        "message_feedback_rating_created_idx", "message_feedback", ["rating", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("message_feedback_rating_created_idx", table_name="message_feedback")
    op.drop_index("message_feedback_conversation_idx", table_name="message_feedback")
    op.drop_index("message_feedback_account_message_uniq", table_name="message_feedback")
    op.drop_table("message_feedback")
