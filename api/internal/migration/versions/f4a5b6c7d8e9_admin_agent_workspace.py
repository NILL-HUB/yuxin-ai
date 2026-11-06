"""admin agent workspace: run records / unified inbox / draft ownership

Revision ID: f4a5b6c7d8e9
Revises: e2f3a4b5c6d8
Create Date: 2026-11-06
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "f4a5b6c7d8e9"
down_revision = "e2f3a4b5c6d8"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "admin_agent_run",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("admin_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trigger", sa.String(length=32), server_default="chat", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="running", nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("tokens", sa.Integer(), nullable=True),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("schedule_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), server_default="", nullable=False),
        sa.Column("error_message", sa.Text(), server_default="", nullable=False),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_admin_agent_run_id"),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["admin_agent.id"],
            name="fk_admin_agent_run_agent_id_admin_agent",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["admin_user_id"],
            ["admin_user.id"],
            name="fk_admin_agent_run_admin_user_id_admin_user",
            ondelete="CASCADE",
        ),
    )
    op.create_index("admin_agent_run_agent_started_idx", "admin_agent_run", ["agent_id", "started_at"])
    op.create_index("admin_agent_run_admin_started_idx", "admin_agent_run", ["admin_user_id", "started_at"])
    op.create_index("admin_agent_run_status_idx", "admin_agent_run", ["status"])

    op.create_table(
        "admin_work_item",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("admin_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("item_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("risk", sa.String(length=16), server_default="medium", nullable=False),
        sa.Column("title", sa.String(length=255), server_default="", nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("source_type", sa.String(length=32), server_default="", nullable=False),
        sa.Column("source_id", sa.String(length=128), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_admin_work_item_id"),
        sa.ForeignKeyConstraint(
            ["admin_user_id"],
            ["admin_user.id"],
            name="fk_admin_work_item_admin_user_id_admin_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["admin_agent.id"],
            name="fk_admin_work_item_agent_id_admin_agent",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "source_type",
            "source_id",
            "item_type",
            name="uq_admin_work_item_source_type_source_id_item_type",
        ),
    )
    op.create_index("admin_work_item_admin_status_idx", "admin_work_item", ["admin_user_id", "status"])
    op.create_index("admin_work_item_agent_created_idx", "admin_work_item", ["agent_id", "created_at"])
    op.create_index("admin_work_item_type_status_idx", "admin_work_item", ["item_type", "status"])

    op.add_column("policy_change_draft", sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("policy_change_draft", sa.Column("admin_user_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column(
        "policy_change_draft",
        sa.Column("risk", sa.String(length=16), server_default="medium", nullable=False),
    )
    op.create_index(
        "policy_change_draft_status_agent_idx",
        "policy_change_draft",
        ["status", "agent_id"],
    )
    # 历史草稿从 impact JSONB 回填；非法 UUID 保持 NULL，不让迁移失败。
    op.execute(
        """
        UPDATE policy_change_draft
        SET agent_id = (impact->>'agent_id')::uuid
        WHERE agent_id IS NULL
          AND impact->>'agent_id' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        """
    )
    op.execute(
        """
        UPDATE policy_change_draft
        SET admin_user_id = (impact->>'created_by')::uuid
        WHERE admin_user_id IS NULL
          AND impact->>'created_by' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        """
    )


def downgrade():
    op.drop_index("policy_change_draft_status_agent_idx", table_name="policy_change_draft")
    op.drop_column("policy_change_draft", "risk")
    op.drop_column("policy_change_draft", "admin_user_id")
    op.drop_column("policy_change_draft", "agent_id")

    op.drop_index("admin_work_item_type_status_idx", table_name="admin_work_item")
    op.drop_index("admin_work_item_agent_created_idx", table_name="admin_work_item")
    op.drop_index("admin_work_item_admin_status_idx", table_name="admin_work_item")
    op.drop_table("admin_work_item")

    op.drop_index("admin_agent_run_status_idx", table_name="admin_agent_run")
    op.drop_index("admin_agent_run_admin_started_idx", table_name="admin_agent_run")
    op.drop_index("admin_agent_run_agent_started_idx", table_name="admin_agent_run")
    op.drop_table("admin_agent_run")
