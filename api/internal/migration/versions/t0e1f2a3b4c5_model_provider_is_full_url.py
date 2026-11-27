"""补 model_provider_config.is_full_url（历史手工加列，从未有迁移记录）

背景（2026-11-27 生产部署实测）：本机开发库的 `model_provider_config` 有
`is_full_url`（`language_model_manager` 读它决定 base_url 是否已是完整
endpoint），但**全仓没有任何迁移创建该列**。生产迁到 head 后缺列，
`GET /admin/model-providers` 直接 500：
    psycopg2.errors.UndefinedColumn: column model_provider_config.is_full_url does not exist

同类事故：`account.deleted_at`（见 s9d0e1f2a3b4）。守卫方式见
`api/scripts/verify_schema_drift.py`（比对 ORM 定义与目标库实际列）。

Revision ID: t0e1f2a3b4c5
Revises: s9d0e1f2a3b4
"""

from alembic import op

revision = "t0e1f2a3b4c5"
down_revision = "s9d0e1f2a3b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE model_provider_config "
        "ADD COLUMN IF NOT EXISTS is_full_url BOOLEAN NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE model_provider_config DROP COLUMN IF EXISTS is_full_url")
