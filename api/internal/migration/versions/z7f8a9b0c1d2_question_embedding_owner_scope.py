"""question embedding owner scope (user / admin / agent)

问法向量表此前只有 `owner_account_id` 一列归属，导致**管理员 / Agent 主体无法建问法向量**
（`_upsert_question_vectors` 里 `owner_account_id is None` 直接 return）。实测：admin
主体的 8 条记忆 anchor 能写（aliases 9 / questions 10），但 `qvec_rows=0` —— 管理端与
Agent 对话的召回因此少了一整条语义通道。

本迁移把三主体归属补齐，与 `user_memory` 表同构（对齐 `MemoryOwnerKey` 的四层映射）：
- `owner_type`：user | admin（NOT NULL，存量默认 user）
- `owner_admin_user_id` / `owner_agent_id`：admin 主体的两级隔离（每 Agent 一份记忆）
- `owner_account_id` 放宽为可空（admin 行没有 account）
- CHECK 约束保证「user 必有 account、admin 必有 admin_user_id」二者互斥

Revision ID: z7f8a9b0c1d2
Revises: z5e6f7a8b9c0
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "z7f8a9b0c1d2"
down_revision = "z5e6f7a8b9c0"
branch_labels = None
depends_on = None

_TABLE = "user_memory_question_embedding_1536"


def upgrade() -> None:
    # 1) 三主体归属列（存量行默认 user）
    op.execute(
        f"ALTER TABLE {_TABLE} "
        "ADD COLUMN IF NOT EXISTS owner_type varchar(16) NOT NULL DEFAULT 'user'"
    )
    op.execute(
        f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS owner_admin_user_id UUID"
    )
    op.execute(f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS owner_agent_id UUID")
    # 2) admin 行没有 account，必须可空
    op.execute(f"ALTER TABLE {_TABLE} ALTER COLUMN owner_account_id DROP NOT NULL")
    # 3) 归属互斥约束（user 有 account 无 admin；admin 有 admin 无 account）
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS ck_qvec_owner_scope")
    op.execute(
        f"""ALTER TABLE {_TABLE} ADD CONSTRAINT ck_qvec_owner_scope CHECK (
              (owner_type = 'user'
               AND owner_account_id IS NOT NULL
               AND owner_admin_user_id IS NULL)
           OR (owner_type = 'admin'
               AND owner_admin_user_id IS NOT NULL
               AND owner_account_id IS NULL)
        )"""
    )
    # 4) 按主体查询的索引（召回时 owner 谓词直接打在问法表上）
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {_TABLE}_owner_scope_idx "
        f"ON {_TABLE} (owner_type, owner_admin_user_id, owner_agent_id)"
    )


def downgrade() -> None:
    # 回滚前必须先清掉 admin 行：它们没有 owner_account_id，恢复 NOT NULL 会失败。
    op.execute(f"DELETE FROM {_TABLE} WHERE owner_type <> 'user'")
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS ck_qvec_owner_scope")
    op.execute(f"DROP INDEX IF EXISTS {_TABLE}_owner_scope_idx")
    op.execute(f"ALTER TABLE {_TABLE} ALTER COLUMN owner_account_id SET NOT NULL")
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS owner_agent_id")
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS owner_admin_user_id")
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS owner_type")
