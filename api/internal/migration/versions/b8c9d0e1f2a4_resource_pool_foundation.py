"""扩展模型池为可调度资源池：作用域、资源定义、多字段凭证

Revision ID: b8c9d0e1f2a4
Revises: t5u6v7w8x9y0
Create Date: 2026-11-05

背景：API 工具凭证独立存储（api_tool_provider.headers）导致两套 key 池、绕过计费。
本迁移给模型池补三个缺口，使其能承载 chat / web_search / api_tool 等所有可调度资源：

- model_pool_config.scope + account_id：平台级 / 账号级资源；
- model_pool_config.resource_config：工具定义（OpenAPI schema、非敏感 header 等）；
- model_key_config.credential_schema + credentials_encrypted：多字段凭证
  （app_id + secret_key 等），旧 key_value_encrypted 保留为单字段快捷路径。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "b8c9d0e1f2a4"
down_revision = "t5u6v7w8x9y0"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "model_pool_config",
        sa.Column("scope", sa.String(length=16), nullable=False, server_default="platform"),
    )
    op.add_column(
        "model_pool_config",
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "model_pool_config",
        sa.Column(
            "resource_config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_index(
        "ix_model_pool_config_scope_account_type",
        "model_pool_config",
        ["scope", "account_id", "model_type"],
    )

    op.add_column(
        "model_key_config",
        sa.Column(
            "credential_schema",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "model_key_config",
        sa.Column(
            "credentials_encrypted",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    # API 工具 Provider 指向资源池行（model_pool_config.id）；旧数据为空时运行时回退旧 headers
    op.add_column(
        "api_tool_provider",
        sa.Column("resource_id", sa.String(length=36), nullable=True),
    )
    op.create_index(
        "ix_api_tool_provider_resource_id",
        "api_tool_provider",
        ["resource_id"],
    )


def downgrade():
    op.drop_index("ix_api_tool_provider_resource_id", table_name="api_tool_provider")
    op.drop_column("api_tool_provider", "resource_id")
    op.drop_column("model_key_config", "credentials_encrypted")
    op.drop_column("model_key_config", "credential_schema")
    op.drop_index("ix_model_pool_config_scope_account_type", table_name="model_pool_config")
    op.drop_column("model_pool_config", "resource_config")
    op.drop_column("model_pool_config", "account_id")
    op.drop_column("model_pool_config", "scope")
