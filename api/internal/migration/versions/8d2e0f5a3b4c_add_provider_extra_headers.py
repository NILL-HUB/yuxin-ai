"""add provider extra_headers

provider 级自定义请求头配置化（替代代码硬编码）：
- model_provider_config.extra_headers（JSONB，admin 可配）：调用该 provider 的所有模型时
  合并进 default_headers（模型级同名头优先）；值支持 {session_id} 占位符
  （进程级稳定会话标识，供网关路由/缓存亲和）；
- 数据迁移：opencode 的 x-opencode-session 头从 language_model_service 的硬编码分支
  迁到本列（仅在该行 extra_headers 仍为空时写入，幂等、不覆盖管理员后续修改）。

计划：docs/superpowers/plans/2026-10-10-search-provider-federation.md（同轮架构收敛）

Revision ID: 8d2e0f5a3b4c
Revises: 7c1d9e4f2a3b
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "8d2e0f5a3b4c"
down_revision = "7c1d9e4f2a3b"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "model_provider_config",
        sa.Column("extra_headers", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.execute(
        """
        UPDATE model_provider_config
        SET extra_headers = '{"x-opencode-session": "{session_id}"}'::jsonb
        WHERE name = 'opencode' AND extra_headers = '{}'::jsonb
        """
    )


def downgrade():
    op.drop_column("model_provider_config", "extra_headers")
