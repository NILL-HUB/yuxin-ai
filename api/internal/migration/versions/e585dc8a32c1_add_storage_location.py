"""add storage_location to knowledge_base + device_id to upload_file

知识库本地/云端标识（用户需求 2026-10-14）：「用户可以自己选择是存本地还是存云端，
存本地则不需要消耗云端存储容量」。本地库的文件只存在于用户电脑上（桌面端读写），
服务端只存路径与元数据，容量统计排除本地文件。

Revision ID: e585dc8a32c1
Revises: cfe4b25bbd97
Create Date: 2026-10-14
"""

from alembic import op
import sqlalchemy as sa

revision = "e585dc8a32c1"
down_revision = "cfe4b25bbd97"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "knowledge_base",
        sa.Column(
            "storage_location",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'cloud'::character varying"),
        ),
    )
    op.create_index(
        "knowledge_base_storage_location_idx", "knowledge_base", ["storage_location"]
    )
    op.add_column(
        "upload_file", sa.Column("device_id", sa.String(length=128), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("upload_file", "device_id")
    op.drop_index("knowledge_base_storage_location_idx", table_name="knowledge_base")
    op.drop_column("knowledge_base", "storage_location")
