"""context artifacts for oversized tool results

Revision ID: 064e1c854fa2
Revises: 4cabe1b1ed52
Create Date: 2026-10-29

超长工具结果 artifact 化：全文入库（可回读），prompt 里只保留摘要 + artifact_id。
"""
from alembic import op
import sqlalchemy as sa

revision = "064e1c854fa2"
down_revision = "4cabe1b1ed52"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "context_artifact",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("message_id", sa.UUID(), nullable=True),
        sa.Column("tool_call_id", sa.String(length=128), nullable=False, server_default=sa.text("''")),
        sa.Column("tool_name", sa.String(length=128), nullable=False, server_default=sa.text("''")),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_context_artifact_id"),
    )
    op.create_index(
        "context_artifact_conversation_idx",
        "context_artifact",
        ["conversation_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("context_artifact_conversation_idx", table_name="context_artifact")
    op.drop_table("context_artifact")
