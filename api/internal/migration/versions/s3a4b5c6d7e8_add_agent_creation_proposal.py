"""agent creation proposal: conductor proposes, admin approves, system creates

Revision ID: s3a4b5c6d7e8
Revises: r2f3a4b5c6d7
Create Date: 2026-10-25

平台级 Agent 首建审批：指挥官发现能力缺口时只写提案，不直接创建；
管理员审批通过后由系统自动创建平台 App（account_id=NULL）并发布进路由池。

设计：docs/superpowers/specs/2026-10-25-platform-agent-lifecycle.md
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "s3a4b5c6d7e8"
down_revision = "r2f3a4b5c6d7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_creation_proposal",
        sa.Column("id", UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("proposer_agent", sa.String(length=64), nullable=False, server_default=sa.text("'conductor'")),
        sa.Column("account_id", UUID(), nullable=True),
        sa.Column("requirement", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("capability_fingerprint", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("similar_agents", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("draft_config", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_app_id", UUID(), nullable=True),
        sa.Column("reviewed_by", UUID(), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.PrimaryKeyConstraint("id", name="pk_agent_creation_proposal_id"),
    )
    op.create_index(
        "agent_creation_proposal_status_created_idx",
        "agent_creation_proposal",
        ["status", "created_at"],
    )
    op.create_index(
        "agent_creation_proposal_account_idx", "agent_creation_proposal", ["account_id"]
    )


def downgrade() -> None:
    op.drop_index("agent_creation_proposal_account_idx", table_name="agent_creation_proposal")
    op.drop_index(
        "agent_creation_proposal_status_created_idx", table_name="agent_creation_proposal"
    )
    op.drop_table("agent_creation_proposal")
