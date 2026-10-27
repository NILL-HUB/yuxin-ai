"""删除 model_pool_config.max_tokens 历史兼容列

Revision ID: b1e2f3a4c5d6
Revises: a7c1e9f2b4d6
Create Date: 2026-10-28

背景：`max_tokens`（总窗口）已由 `max_input_tokens` / `max_output_tokens` 拆分取代，
此前作为历史兼容字段保留并在写入时派生。按离线开发模式规范，不再为旧数据/旧客户端
保留第二套字段：读取路径与写入路径已全部改用拆分字段，本迁移删除该列。
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "b1e2f3a4c5d6"
down_revision = "a7c1e9f2b4d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("model_pool_config", "max_tokens")


def downgrade() -> None:
    op.add_column(
        "model_pool_config",
        sa.Column("max_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.execute(
        sa.text(
            "UPDATE model_pool_config "
            "SET max_tokens = COALESCE(max_input_tokens, 0) + COALESCE(max_output_tokens, 0)"
        )
    )
