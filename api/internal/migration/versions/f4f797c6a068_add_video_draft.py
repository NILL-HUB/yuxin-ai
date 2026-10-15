"""add video_draft and video_draft_revision

出片草稿：把 video_finish 的编辑计划（``normalize_plan`` 的 schema）持久化 + 版本化，
支持路径级编辑（set/append/remove/move）与回滚；渲染与 video_finish 共用
``VideoEditService.render_finish_plan``（单一权威）。

用户需求（2026-10-15）：一键成片后预览的应是**草稿**而非成片，可手动调整或让小钰
精调微调；出片工具化/碎片化，每一步有迹可循，可精准调节参数。

Revision ID: f4f797c6a068
Revises: 6adf0187e95d
Create Date: 2026-10-15
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "f4f797c6a068"
down_revision = "6adf0187e95d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "video_draft",
        sa.Column("id", postgresql.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("owner_account_id", postgresql.UUID(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("plan", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'draft'::character varying"),
        ),
        sa.Column("rendered_document_id", postgresql.UUID(), nullable=True),
        sa.Column("rendered_local_path", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("source_conversation_id", postgresql.UUID(), nullable=True),
        sa.Column("source_message_id", postgresql.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(
            ["owner_account_id"], ["account.id"], name="video_draft_owner_account_id_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["rendered_document_id"],
            ["knowledge_document.id"],
            name="video_draft_rendered_document_id_fkey",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_video_draft_id"),
    )
    op.create_index("video_draft_owner_status_idx", "video_draft", ["owner_account_id", "status"])

    op.create_table(
        "video_draft_revision",
        sa.Column("id", postgresql.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("draft_id", postgresql.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("plan", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column(
            "change_summary",
            sa.String(length=500),
            nullable=False,
            server_default=sa.text("''::character varying"),
        ),
        sa.Column(
            "edited_by",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'agent'::character varying"),
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(
            ["draft_id"], ["video_draft.id"], name="video_draft_revision_draft_id_fkey", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_video_draft_revision_id"),
        sa.UniqueConstraint("draft_id", "version", name="uq_video_draft_revision_draft_version"),
    )
    op.create_index(
        "video_draft_revision_draft_version_idx", "video_draft_revision", ["draft_id", "version"]
    )


def downgrade() -> None:
    op.drop_index("video_draft_revision_draft_version_idx", table_name="video_draft_revision")
    op.drop_table("video_draft_revision")
    op.drop_index("video_draft_owner_status_idx", table_name="video_draft")
    op.drop_table("video_draft")
