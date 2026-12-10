"""single active undo entry

Revision ID: zd1e2f3a4b5c
Revises: zc3d4e5f6a7b
Create Date: 2026-12-10

单槽撤销的结构性保证：同一 (account_id, conversation_id) 同时只允许一条 `active`。

## 为什么必须加索引

旧实现靠应用层「先 supersede 再 insert」：
```
T1: supersede → 无 → insert A(active)
T2: supersede（看不到 T1 的 A）→ insert B(active)
```
两个并发登记（Agent 同一批改了 2 个定时任务，实测间隔 0.5ms）会各插一条 active。
界面只显示最近的 B；用户点「撤销上一步」只撤 B，A 仍 active → 刷新又出现提醒，
用户看到的是「点了撤销但没生效」。

## 历史数据

同一槽位若有重复 active，保留 `created_at` 最新的一条（`IS NOT DISTINCT FROM`
处理 conversation_id 为 NULL），其余标记 superseded——它们的动作**不回滚**，
因为单槽语义本来只承诺「最近一步」。
"""

from alembic import op


revision = "zd1e2f3a4b5c"
down_revision = "zc3d4e5f6a7b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) 历史去重：每个槽位只留最新一条 active
    op.execute(
        """
        UPDATE agent_undo_entry e
        SET status = 'superseded', superseded_at = CURRENT_TIMESTAMP(0)
        WHERE e.status = 'active'
          AND EXISTS (
              SELECT 1 FROM agent_undo_entry n
              WHERE n.account_id = e.account_id
                AND n.conversation_id IS NOT DISTINCT FROM e.conversation_id
                AND n.status = 'active'
                AND (
                    n.created_at > e.created_at
                    OR (n.created_at = e.created_at AND n.id > e.id)
                )
          )
        """
    )
    # 2) 结构性唯一：并发插入第二条 active 直接冲突，由应用层重试收敛
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS agent_undo_entry_single_active_idx
        ON agent_undo_entry (
            account_id,
            COALESCE(conversation_id, '00000000-0000-0000-0000-000000000000'::uuid)
        )
        WHERE status = 'active'
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS agent_undo_entry_single_active_idx")
