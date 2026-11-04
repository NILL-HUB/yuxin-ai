"""cli provider name unique per scope

Revision ID: x7f8a9b0c1d2
Revises: w4d5e6f7a8b9
Create Date: 2026-11-04

`cli_provider.name` 是 CLI 工具来源的「唯一标识」（管理端文案即如此），但此前
没有唯一约束：重复注册会生成同名 provider 与重复工具名，污染工具池候选。
Postgres 唯一索引把 NULL 视为互不相等，因此用两个部分唯一索引分别覆盖
平台级（account_id IS NULL）与账号级（account_id 非 NULL）两个命名空间。
"""
from alembic import op
import sqlalchemy as sa

revision = "x7f8a9b0c1d2"
down_revision = "w4d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_cli_provider_platform_name",
        "cli_provider",
        ["name"],
        unique=True,
        postgresql_where=sa.text("account_id IS NULL"),
    )
    op.create_index(
        "uq_cli_provider_account_name",
        "cli_provider",
        ["account_id", "name"],
        unique=True,
        postgresql_where=sa.text("account_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_cli_provider_account_name", table_name="cli_provider")
    op.drop_index("uq_cli_provider_platform_name", table_name="cli_provider")
