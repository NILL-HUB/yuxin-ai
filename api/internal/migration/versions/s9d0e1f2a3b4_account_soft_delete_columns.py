"""补 account 软删三列（历史手工加列，从未有迁移记录）

背景（2026-11-27 生产部署实测）：本机开发库的 `account` 表有 `deleted_at` /
`deleted_by` / `deleted_reason`，但**全仓没有任何迁移创建这三列**（grep 所有
versions 均无 account + deleted_at 的 add_column）。结果是新环境（生产）迁移跑到
head 后表仍缺列，用户端登录 `/auth/password-login` 直接 500：
    psycopg2.errors.UndefinedColumn: column account.deleted_at does not exist

本迁移按 Account 模型定义补齐（幂等：ADD COLUMN IF NOT EXISTS，老库不受影响）。

Revision ID: s9d0e1f2a3b4
Revises: r8c9d0e1f2a3
"""

import sqlalchemy as sa
from alembic import op

revision = "s9d0e1f2a3b4"
down_revision = "r8c9d0e1f2a3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE account ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP WITHOUT TIME ZONE"
    )
    op.execute("ALTER TABLE account ADD COLUMN IF NOT EXISTS deleted_by UUID")
    op.execute(
        "ALTER TABLE account ADD COLUMN IF NOT EXISTS deleted_reason VARCHAR(1024) "
        "NOT NULL DEFAULT ''::character varying"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE account DROP COLUMN IF EXISTS deleted_reason")
    op.execute("ALTER TABLE account DROP COLUMN IF EXISTS deleted_by")
    op.execute("ALTER TABLE account DROP COLUMN IF EXISTS deleted_at")
