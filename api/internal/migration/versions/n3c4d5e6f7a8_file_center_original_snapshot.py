"""文件中心双快照版本：file_center_entry.original_upload_file_id

背景（2026-10-19 用户拍板）：文件编辑采用「双快照」——任一时刻只保留
「原始版本 + 最新版本」两份。本列在首次编辑时记下当时的 upload_file_id
作为原始快照锚点（恢复原始用）；当前版本仍由 upload_file_id 指向；
中间修改版本不保留（保存时静默清理上一个非原始版本）。

Revision ID: n3c4d5e6f7a8
Revises: m9d1a2b3c4e5
Create Date: 2026-10-19
"""

import sqlalchemy as sa
from alembic import op

revision = "n3c4d5e6f7a8"
down_revision = "m9d1a2b3c4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "file_center_entry",
        sa.Column("original_upload_file_id", sa.UUID(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("file_center_entry", "original_upload_file_id")
