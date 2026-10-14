"""add platform_draft

平台发布草稿：成片 → 待发布内容（标题/正文/话题/封面 + 状态机），文件本身留在
知识库文档（本地库时只在用户电脑上）。用户要求「未发布成品默认存本机草稿，
可预览/改进，审批后发布」。

Revision ID: 6adf0187e95d
Revises: e585dc8a32c1
Create Date: 2026-10-14
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "6adf0187e95d"
down_revision = "e585dc8a32c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_draft",
        sa.Column("id", postgresql.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("owner_account_id", postgresql.UUID(), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False, server_default=sa.text("'xhs'::character varying")),
        sa.Column("document_id", postgresql.UUID(), nullable=True),
        sa.Column("local_path", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("device_id", sa.String(length=128), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("title", sa.String(length=255), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("caption", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("topics", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("cover_document_id", postgresql.UUID(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'draft'::character varying")),
        sa.Column("published_url", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(["owner_account_id"], ["account.id"], name="platform_draft_owner_account_id_fkey"),
        sa.ForeignKeyConstraint(["document_id"], ["knowledge_document.id"], name="platform_draft_document_id_fkey"),
        sa.ForeignKeyConstraint(["cover_document_id"], ["knowledge_document.id"], name="platform_draft_cover_document_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="pk_platform_draft_id"),
    )
    op.create_index("platform_draft_owner_status_idx", "platform_draft", ["owner_account_id", "status"])
    op.create_index("platform_draft_platform_idx", "platform_draft", ["platform"])


def downgrade() -> None:
    op.drop_index("platform_draft_platform_idx", table_name="platform_draft")
    op.drop_index("platform_draft_owner_status_idx", table_name="platform_draft")
    op.drop_table("platform_draft")
