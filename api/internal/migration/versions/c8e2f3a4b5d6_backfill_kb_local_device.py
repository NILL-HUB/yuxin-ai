"""backfill knowledge_base.local_device_id for legacy local bases

设备可见性语义（2026-10-17）上线前建的本地库没有归属设备记录：一次性回填为
该账号**最近在线的桌面设备**（desktop_device.last_seen_at 最新）——账号无设备
记录时保持空（此后一律不可见，属安全默认）。新库由创建链路写入归属，无需回填。

Revision ID: c8e2f3a4b5d6
Revises: b7d1e2f3a4c5
Create Date: 2026-10-17
"""

from alembic import op

revision = "c8e2f3a4b5d6"
down_revision = "b7d1e2f3a4c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 借用 b7 迁移的索引做账号维度回填（子查询按 last_seen_at 取最近设备）
    op.execute(
        """
        UPDATE knowledge_base kb
        SET local_device_id = COALESCE(
            (
                SELECT dd.device_id
                FROM desktop_device dd
                WHERE dd.account_id = kb.owner_account_id
                ORDER BY dd.last_seen_at DESC NULLS LAST
                LIMIT 1
            ),
            ''
        )
        WHERE kb.storage_location = 'local'
          AND kb.local_device_id = ''
          AND kb.owner_account_id IS NOT NULL
        """
    )


def downgrade() -> None:
    # 回填不可逆（无法区分"回填前就为空"与"回填后仍为空"）——不做操作
    pass
