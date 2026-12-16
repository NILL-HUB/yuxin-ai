"""KB fusion indexes: my_assets unique + reference lookup indexes.

Revision ID: f9c8b7a6d5e4
Revises: a6b7c8d9e0f1
Create Date: 2026-12-16
"""
from alembic import op
import sqlalchemy as sa

revision = "f9c8b7a6d5e4"
down_revision = "a6b7c8d9e0f1"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "knowledge_base_my_assets_uniq",
        "knowledge_base",
        ["owner_account_id"],
        unique=True,
        postgresql_where=sa.text("created_from = 'my_assets'"),
    )
    op.create_index(
        "ix_file_center_entry_original_upload_file",
        "file_center_entry",
        ["original_upload_file_id"],
    )
    op.create_index(
        "ix_knowledge_document_upload_file",
        "knowledge_document",
        ["upload_file_id"],
    )


def downgrade():
    op.drop_index("ix_knowledge_document_upload_file", table_name="knowledge_document")
    op.drop_index(
        "ix_file_center_entry_original_upload_file",
        table_name="file_center_entry",
    )
    op.drop_index("knowledge_base_my_assets_uniq", table_name="knowledge_base")
