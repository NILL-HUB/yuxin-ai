"""回收站条目记录云端占用字节（size_bytes）

Revision ID: a7c1e9f2b4d6
Revises: d4e5f6a7b8c1
Create Date: 2026-10-28

背景：回收站留存期内底层文件仍占用对象存储与账号配额，但此前没有任何字段
记录“这一条占多少”。前端只能看到条目数量，用量汇总把回收站混在 other_bytes，
用户无法归因，也无法做账号级回收站容量上限。

本迁移只做两件事：
1. 加列 `recycle_bin.size_bytes`（默认 0）；
2. 按快照回填存量条目：upload_file / knowledge_document / knowledge_base，
   计入主文件 + 帧文件，排除 `storage_backend='desktop_local'`（本机文件不占云端配额）。

回填不做 key 去重：历史快照里同一 key 的多条记录属极少数，运行期新增条目统一走
`RecycleBinService._snapshot_cloud_bytes()`（已按 key 去重）。回填可重复执行
（只处理 size_bytes = 0 的行）。
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "a7c1e9f2b4d6"
down_revision = "d4e5f6a7b8c1"
branch_labels = None
depends_on = None


_BACKFILL_SQL = """
UPDATE recycle_bin
SET size_bytes = CASE resource_type
    WHEN 'upload_file' THEN
        CASE
            WHEN COALESCE(snapshot->'main'->>'storage_backend', '') = 'desktop_local' THEN 0
            ELSE COALESCE((snapshot->'main'->>'size')::bigint, 0)
        END
    WHEN 'knowledge_document' THEN
        (CASE
            WHEN COALESCE(snapshot->'upload_file'->>'storage_backend', '') = 'desktop_local' THEN 0
            ELSE COALESCE((snapshot->'upload_file'->>'size')::bigint, 0)
        END)
        + COALESCE((
            SELECT SUM(
                CASE
                    WHEN COALESCE(frame->>'storage_backend', '') = 'desktop_local' THEN 0
                    ELSE COALESCE((frame->>'size')::bigint, 0)
                END
            )
            FROM jsonb_array_elements(COALESCE(snapshot->'frames', '[]'::jsonb)) AS frame
        ), 0)
    WHEN 'knowledge_base' THEN
        COALESCE((
            SELECT SUM(
                CASE
                    WHEN COALESCE(doc->'_upload_file'->>'storage_backend', '') = 'desktop_local' THEN 0
                    ELSE COALESCE((doc->'_upload_file'->>'size')::bigint, 0)
                END
            )
            FROM jsonb_array_elements(COALESCE(snapshot->'documents', '[]'::jsonb)) AS doc
        ), 0)
        + COALESCE((
            SELECT SUM(
                CASE
                    WHEN COALESCE(frame->>'storage_backend', '') = 'desktop_local' THEN 0
                    ELSE COALESCE((frame->>'size')::bigint, 0)
                END
            )
            FROM jsonb_array_elements(COALESCE(snapshot->'documents', '[]'::jsonb)) AS doc,
                 jsonb_array_elements(COALESCE(doc->'_frames', '[]'::jsonb)) AS frame
        ), 0)
    ELSE 0
END
WHERE size_bytes = 0
  AND resource_type IN ('upload_file', 'knowledge_document', 'knowledge_base')
"""


def upgrade() -> None:
    op.add_column(
        "recycle_bin",
        sa.Column(
            "size_bytes",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.create_index(
        "recycle_bin_account_status_idx",
        "recycle_bin",
        ["deleted_by", "status"],
    )
    op.execute(sa.text(_BACKFILL_SQL))


def downgrade() -> None:
    op.drop_index("recycle_bin_account_status_idx", table_name="recycle_bin")
    op.drop_column("recycle_bin", "size_bytes")
