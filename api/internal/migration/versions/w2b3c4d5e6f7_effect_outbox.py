"""effect outbox

Revision ID: w2b3c4d5e6f7
Revises: w1a2b3c4d5e6
Create Date: 2026-11-03

编排类副作用持久队列：幂等 key、保序、指数退避、重启恢复。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "w2b3c4d5e6f7"
down_revision = "w1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "effect",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("dedupe_key", sa.String(length=255), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'pending'::character varying")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("5")),
        sa.Column("due_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("order_key", sa.String(length=128), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_effect_id"),
        sa.UniqueConstraint("kind", "dedupe_key", name="uq_effect_kind_dedupe"),
    )
    op.create_index("effect_status_due_idx", "effect", ["status", "due_at"])
    op.create_index("effect_order_created_idx", "effect", ["order_key", "created_at"])


def downgrade() -> None:
    op.drop_index("effect_order_created_idx", table_name="effect")
    op.drop_index("effect_status_due_idx", table_name="effect")
    op.drop_table("effect")
