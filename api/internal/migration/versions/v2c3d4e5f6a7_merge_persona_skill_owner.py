"""合并 persona 与 skill_package owner 两条迁移分支（恢复单 head）

两条分支都基于 u1f2a3b4c5d6，彼此无依赖：
- v2a3b4c5d6e7：合伙人分身（persona_* 表）
- v2b3c4d5e6f7：技能包归属（skill_package.owner_account_id）

Revision ID: v2c3d4e5f6a7
Revises: v2a3b4c5d6e7, v2b3c4d5e6f7
"""

from alembic import op

revision = "v2c3d4e5f6a7"
down_revision = ("v2a3b4c5d6e7", "v2b3c4d5e6f7")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
