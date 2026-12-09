"""browser profile (persistent login state)

Revision ID: z9b0c1d2e3f4
Revises: 7c4d5e6f8a9b
Create Date: 2026-12-10

P0：云端浏览器持久登录态。

`browser_automation_worker` 每次 `new_context()` 都是全新浏览器，登录态
一回收就丢（Manus 也承认这点，只能让用户「temporarily take control of the
browser」）。本表存账号级加密 `storage_state`，登录一次长期复用。

幂等：`CREATE TABLE IF NOT EXISTS`（本地/生产都可能手工建过）。
down_revision 指向**当前唯一 head** `7c4d5e6f8a9b`（经
`internal/migration/graph_guard.py` 确认迁移图健康、单 head）。
"""

from alembic import op
import sqlalchemy as sa


revision = "z9b0c1d2e3f4"
down_revision = "7c4d5e6f8a9b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS browser_profile (
            id UUID NOT NULL DEFAULT uuid_generate_v4(),
            account_id UUID NOT NULL,
            encrypted_state TEXT NOT NULL DEFAULT '',
            state_bytes INTEGER NOT NULL DEFAULT 0,
            last_login_at TIMESTAMP NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
            CONSTRAINT pk_browser_profile_id PRIMARY KEY (id)
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS browser_profile_account_unique_idx
        ON browser_profile (account_id)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS browser_profile")
