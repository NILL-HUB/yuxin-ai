"""主动邮件通道：outbox / inbound 两张表

Revision ID: p0a1b2c3d4e5
Revises: z9c1b2a3d4e5
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "p0a1b2c3d4e5"
down_revision = "z9c1b2a3d4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "proactive_email_outbox",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("uuid_generate_v4()"),
            nullable=False,
        ),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("feed_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "message_id_header",
            sa.String(length=512),
            server_default=sa.text("''::character varying"),
            nullable=False,
        ),
        sa.Column(
            "token",
            sa.String(length=64),
            server_default=sa.text("''::character varying"),
            nullable=False,
        ),
        sa.Column(
            "to_email",
            sa.String(length=255),
            server_default=sa.text("''::character varying"),
            nullable=False,
        ),
        sa.Column(
            "subject",
            sa.String(length=512),
            server_default=sa.text("''::character varying"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'sent'::character varying"),
            nullable=False,
        ),
        sa.Column(
            "error", sa.Text(), server_default=sa.text("''::text"), nullable=False
        ),
        sa.Column(
            "sent_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
            nullable=False,
        ),
        sa.Column("replied_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_proactive_email_outbox_account_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_proactive_email_outbox_id"),
    )
    op.create_index(
        "proactive_email_outbox_account_idx",
        "proactive_email_outbox",
        ["account_id", "sent_at"],
    )

    op.create_table(
        "proactive_email_inbound",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("uuid_generate_v4()"),
            nullable=False,
        ),
        sa.Column("message_id", sa.String(length=512), nullable=False),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("outbox_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "from_email",
            sa.String(length=255),
            server_default=sa.text("''::character varying"),
            nullable=False,
        ),
        sa.Column(
            "subject",
            sa.String(length=512),
            server_default=sa.text("''::character varying"),
            nullable=False,
        ),
        sa.Column(
            "body_text", sa.Text(), server_default=sa.text("''::text"), nullable=False
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'processed'::character varying"),
            nullable=False,
        ),
        sa.Column(
            "error", sa.Text(), server_default=sa.text("''::text"), nullable=False
        ),
        sa.Column(
            "received_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_proactive_email_inbound_account_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["outbox_id"],
            ["proactive_email_outbox.id"],
            name="fk_proactive_email_inbound_outbox_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_proactive_email_inbound_id"),
        sa.UniqueConstraint("message_id", name="uq_proactive_email_inbound_message_id"),
    )
    op.create_index(
        "proactive_email_inbound_account_idx",
        "proactive_email_inbound",
        ["account_id", "received_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "proactive_email_inbound_account_idx", table_name="proactive_email_inbound"
    )
    op.drop_table("proactive_email_inbound")
    op.drop_index(
        "proactive_email_outbox_account_idx", table_name="proactive_email_outbox"
    )
    op.drop_table("proactive_email_outbox")
