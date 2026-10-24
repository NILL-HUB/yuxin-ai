"""merge pool-governance and quality-signal heads

Revision ID: q1a2b3c4d5e6
Revises: o2b3c4d5e6f7, p4e5f6a7b8c9
Create Date: 2026-10-24

两个并行分支都以 n1a2b3c4d5e6 为父节点：
- o2b3c4d5e6f7: pool governance consolidation
- p4e5f6a7b8c9: quality signal facts

API 启动时 `alembic upgrade head` 要求单 head；本迁移只做图收敛，不产生 DDL。
"""

revision = "q1a2b3c4d5e6"
down_revision = ("o2b3c4d5e6f7", "p4e5f6a7b8c9")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
