"""技能包归属：skill_package.owner_account_id（涌现技能与 Skills 同源）

背景（2026-11-28）：用户要求「涌现的技能直接和 Skills 同源」——技能涌现产物除了
Neo4j Skill 节点外，同步落 `skill_package`（executor_type=prompt），带
`owner_account_id`：

- NULL = 平台技能（所有人可用，保持原行为）；
- 非空 = 用户私有技能，仅本人可见/可绑定；他人只能通过「引用该技能的已发布 App
  （用户分身的载体）」间接使用。

Revision ID: v2b3c4d5e6f7
Revises: u1f2a3b4c5d6
"""

from alembic import op

revision = "v2b3c4d5e6f7"
down_revision = "u1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE skill_package ADD COLUMN IF NOT EXISTS owner_account_id UUID")
    op.execute(
        "CREATE INDEX IF NOT EXISTS skill_package_owner_account_idx "
        "ON skill_package (owner_account_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS skill_package_owner_account_idx")
    op.execute("ALTER TABLE skill_package DROP COLUMN IF EXISTS owner_account_id")
