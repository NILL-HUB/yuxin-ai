"""conversation/message 归属与从属外键（补孤儿根源）

背景（2026-11-11 清理事故）：`conversation.created_by` 与 `message.created_by`
**没有外键**，`message` 表更是一条 FK 都没有（连 `conversation_id` 都无约束）。
后果：
- 删账号时 PG 不报错也不级联 → 对话/消息变成指向不存在账号的**空壳**，
  仍留在对话列表里（本次实测清理出孤儿对话 579、孤儿消息 760）；
- 删对话时不会删消息 → message 表可长期累积无主数据。

本迁移补三条外键，全部 `ON DELETE CASCADE`（对话与消息是用户私有数据，
删账号即删数据；删对话即删其消息），并清理加约束前的存量孤儿。

Revision ID: z9c1b2a3d4e5
Revises: z7f8a9b0c1d2
"""

from __future__ import annotations

from alembic import op

revision = "z9c1b2a3d4e5"
down_revision = "z7f8a9b0c1d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 0) 加约束前清存量孤儿（不清理会让 ADD CONSTRAINT 直接失败）
    op.execute(
        "DELETE FROM message m WHERE NOT EXISTS "
        "(SELECT 1 FROM conversation c WHERE c.id = m.conversation_id)"
    )
    op.execute(
        "DELETE FROM message m WHERE NOT EXISTS "
        "(SELECT 1 FROM account a WHERE a.id = m.created_by)"
    )
    op.execute(
        "DELETE FROM conversation c WHERE c.created_by IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM account a WHERE a.id = c.created_by)"
    )

    # 1) 幂等：重复执行不报错
    for name, tbl in (
        ("fk_message_conversation_id", "message"),
        ("fk_message_created_by", "message"),
        ("fk_conversation_created_by", "conversation"),
    ):
        op.execute(f"ALTER TABLE {tbl} DROP CONSTRAINT IF EXISTS {name}")

    # 2) 删对话 → 级联删消息（根治孤儿消息）
    op.execute(
        "ALTER TABLE message ADD CONSTRAINT fk_message_conversation_id "
        "FOREIGN KEY (conversation_id) REFERENCES conversation(id) ON DELETE CASCADE"
    )
    # 3) 删账号 → 级联删消息
    op.execute(
        "ALTER TABLE message ADD CONSTRAINT fk_message_created_by "
        "FOREIGN KEY (created_by) REFERENCES account(id) ON DELETE CASCADE"
    )
    # 4) 删账号 → 级联删对话（created_by 可空：访客/系统会话不受影响）
    op.execute(
        "ALTER TABLE conversation ADD CONSTRAINT fk_conversation_created_by "
        "FOREIGN KEY (created_by) REFERENCES account(id) ON DELETE CASCADE"
    )

    # 5) FK 列索引（级联删除与按人查询都靠它）
    op.execute(
        "CREATE INDEX IF NOT EXISTS message_conversation_id_idx ON message (conversation_id)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS message_created_by_idx ON message (created_by)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS conversation_created_by_idx ON conversation (created_by)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE message DROP CONSTRAINT IF EXISTS fk_message_conversation_id")
    op.execute("ALTER TABLE message DROP CONSTRAINT IF EXISTS fk_message_created_by")
    op.execute(
        "ALTER TABLE conversation DROP CONSTRAINT IF EXISTS fk_conversation_created_by"
    )
    op.execute("DROP INDEX IF EXISTS message_conversation_id_idx")
    op.execute("DROP INDEX IF EXISTS message_created_by_idx")
    op.execute("DROP INDEX IF EXISTS conversation_created_by_idx")
