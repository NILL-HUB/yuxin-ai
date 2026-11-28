"""媒体资产表补 owner 约束与 admin 索引（2026-11-28 审计 P2）

与 user_memory / 向量分表同源：owner_type 与归属列必须自洽（user 必有 account、
admin 必有 admin_user），否则会出现「无主资产」被任何主体读到；admin 侧补
(owner_admin_user_id, created_at) 索引，避免管理员时间线查询全表扫。

Revision ID: 39b119e69a93
Revises: d2e3f4a5b6c7
"""

from __future__ import annotations

from alembic import op

revision = "39b119e69a93"
down_revision = "d2e3f4a5b6c7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 先清理违反约束的历史坏行（owner_type=user 但 account 为空等），
    # 否则 ADD CONSTRAINT 会直接失败。
    op.execute(
        "DELETE FROM memory_media_asset WHERE owner_type = 'user' "
        "AND owner_account_id IS NULL AND owner_admin_user_id IS NULL"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'ck_memory_media_asset_owner_subject'
            ) THEN
                ALTER TABLE memory_media_asset
                ADD CONSTRAINT ck_memory_media_asset_owner_subject CHECK (
                    (owner_type = 'user' AND owner_account_id IS NOT NULL)
                    OR (owner_type <> 'user' AND owner_admin_user_id IS NOT NULL)
                );
            END IF;
        END
        $$;
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS memory_media_asset_admin_owner_idx "
        "ON memory_media_asset (owner_admin_user_id, created_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS memory_media_asset_admin_owner_idx")
    op.execute(
        "ALTER TABLE memory_media_asset "
        "DROP CONSTRAINT IF EXISTS ck_memory_media_asset_owner_subject"
    )
