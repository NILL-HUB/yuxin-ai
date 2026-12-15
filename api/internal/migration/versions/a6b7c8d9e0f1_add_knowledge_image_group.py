"""知识库多图关联（图片组）

Revision ID: a6b7c8d9e0f1
Revises: b4c5d6e7f8a9
Create Date: 2026-12-16

新增两张表：
- knowledge_image_group：图片组（名称/描述/封面，归属账号与知识库）；
- knowledge_image_group_item：组内图片素材关联（排序、caption、唯一约束）。
"""
from alembic import op
import sqlalchemy as sa


revision = "a6b7c8d9e0f1"
down_revision = "b4c5d6e7f8a9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_image_group",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("knowledge_base_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=255), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("description", sa.Text(), server_default=sa.text("''::text"), nullable=False),
        sa.Column("cover_document_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["account.id"], name="fk_knowledge_image_group_account_id_account"),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id"],
            ["knowledge_base.id"],
            name="fk_knowledge_image_group_kb_id_knowledge_base",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_image_group_id"),
    )
    op.create_index("knowledge_image_group_kb_idx", "knowledge_image_group", ["knowledge_base_id"])
    op.create_index("knowledge_image_group_account_idx", "knowledge_image_group", ["account_id"])

    op.create_table(
        "knowledge_image_group_item",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("group_id", sa.UUID(), nullable=False),
        sa.Column("knowledge_base_id", sa.UUID(), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("knowledge_document_id", sa.UUID(), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("caption", sa.Text(), server_default=sa.text("''::text"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["account.id"], name="fk_knowledge_image_group_item_account_id_account"),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["knowledge_image_group.id"],
            name="fk_knowledge_image_group_item_group_id_group",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id"],
            ["knowledge_base.id"],
            name="fk_knowledge_image_group_item_kb_id_knowledge_base",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["knowledge_document_id"],
            ["knowledge_document.id"],
            name="fk_knowledge_image_group_item_doc_id_knowledge_document",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_image_group_item_id"),
        sa.UniqueConstraint("group_id", "knowledge_document_id", name="uq_knowledge_image_group_item_pair"),
    )
    op.create_index("knowledge_image_group_item_group_idx", "knowledge_image_group_item", ["group_id"])
    op.create_index("knowledge_image_group_item_doc_idx", "knowledge_image_group_item", ["knowledge_document_id"])
    op.create_index("knowledge_image_group_item_kb_idx", "knowledge_image_group_item", ["knowledge_base_id"])


def downgrade() -> None:
    op.drop_index("knowledge_image_group_item_kb_idx", table_name="knowledge_image_group_item")
    op.drop_index("knowledge_image_group_item_doc_idx", table_name="knowledge_image_group_item")
    op.drop_index("knowledge_image_group_item_group_idx", table_name="knowledge_image_group_item")
    op.drop_table("knowledge_image_group_item")
    op.drop_index("knowledge_image_group_account_idx", table_name="knowledge_image_group")
    op.drop_index("knowledge_image_group_kb_idx", table_name="knowledge_image_group")
    op.drop_table("knowledge_image_group")
