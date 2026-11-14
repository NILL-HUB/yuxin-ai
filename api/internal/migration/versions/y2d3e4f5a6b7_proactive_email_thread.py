"""主动邮件线程：同一主题多轮往返（last_inbound/last_agent/turn_count）

Revision ID: y2d3e4f5a6b7
Revises: x1c2d3e4f5a6
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "y2d3e4f5a6b7"
down_revision = "x1c2d3e4f5a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "proactive_email_outbox",
        sa.Column(
            "last_inbound_message_id",
            sa.String(length=512),
            server_default=sa.text("''::character varying"),
            nullable=False,
        ),
    )
    op.add_column(
        "proactive_email_outbox",
        sa.Column(
            "last_agent_message_id",
            sa.String(length=512),
            server_default=sa.text("''::character varying"),
            nullable=False,
        ),
    )
    op.add_column(
        "proactive_email_outbox",
        sa.Column(
            "turn_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("proactive_email_outbox", "turn_count")
    op.drop_column("proactive_email_outbox", "last_agent_message_id")
    op.drop_column("proactive_email_outbox", "last_inbound_message_id")
