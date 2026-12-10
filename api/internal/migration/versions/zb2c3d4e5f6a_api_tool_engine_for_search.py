"""api_tool 增加引擎与适配器字段（搜索端点迁入 API 工具域）

背景（2026-12-10）：搜索供应商此前以 `model_pool_config(model_type='web_search')` 承载，
并出现在「公共 AI 配置」板块（`public_ai_feature_config.web_search`），属于概念错位——
搜索是**工具面**能力，应进 API 工具的配置池 / 凭证池 / 计费池。

本迁移只做**结构扩展**（不改行为）：
- `engine`：`http`（默认，既有通用 HTTP 工具）/ `search`（搜索端点，执行走
  `web_search.SEARCH_PROVIDER_ADAPTERS` 的专用适配器归一化响应）
- `adapter_key`：`engine='search'` 时对应的适配器名（bocha / deepseek / ddgs …）
- `priority`：搜索降级链顺序（沿用原 model_pool_config.priority 语义；数值越大越优先）
- `enabled`：端点开关（搜索供应商的 active 语义；HTTP 工具默认启用）

Revision ID: zb2c3d4e5f6a
Revises: za1c2d3e4f5a6
Create Date: 2026-12-10
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "zb2c3d4e5f6a"
down_revision = "za1c2d3e4f5a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "api_tool",
        sa.Column(
            "engine",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'http'::character varying"),
            comment="执行引擎：http=通用 HTTP 工具；search=搜索端点（专用适配器归一化）",
        ),
    )
    op.add_column(
        "api_tool",
        sa.Column(
            "adapter_key",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("''::character varying"),
            comment="engine=search 时的适配器键（对应 SEARCH_PROVIDER_ADAPTERS）",
        ),
    )
    op.add_column(
        "api_tool",
        sa.Column(
            "priority",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
            comment="搜索端点降级链顺序：数值越大越优先",
        ),
    )
    op.add_column(
        "api_tool",
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
            comment="端点开关",
        ),
    )
    op.create_index("api_tool_engine_idx", "api_tool", ["engine"])


def downgrade() -> None:
    op.drop_index("api_tool_engine_idx", table_name="api_tool")
    op.drop_column("api_tool", "enabled")
    op.drop_column("api_tool", "priority")
    op.drop_column("api_tool", "adapter_key")
    op.drop_column("api_tool", "engine")
