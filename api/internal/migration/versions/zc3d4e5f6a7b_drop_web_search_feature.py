"""删除 public_ai_feature_config 的 web_search 行（搜索并入 API 工具计费池）

背景（2026-12-10）：搜索端点迁入 API 工具域后，计费开关由 `feature_key='api_tool'`
承担；「公共 AI 配置」板块不应再出现搜索条目（那是「AI 功能绑模型」的语义）。

`PublicAIFeatureService.ensure_builtin_features()` 是**只增不删**的同步机制
（见 AGENTS.md「只增不删型同步机制的残留」），代码里移除 `_BUILTIN_FEATURES` 条目
并不会删除 DB 行，因此必须由本迁移定向清理，否则该卡片会长期残留在 admin 页面。

Revision ID: zc3d4e5f6a7b
Revises: zb2c3d4e5f6a
Create Date: 2026-12-10
"""
from __future__ import annotations

from alembic import op

revision = "zc3d4e5f6a7b"
down_revision = "zb2c3d4e5f6a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM public_ai_feature_config WHERE feature_key = 'web_search'")


def downgrade() -> None:
    op.execute(
        """
        INSERT INTO public_ai_feature_config (
            feature_key, feature_name, feature_category, feature_description,
            model_config_id, enabled, fallback_tier, extra_config, model_type, billable
        )
        SELECT 'web_search', '网页搜索', 'tool',
               '联网搜索供应商调用（按次计价；已迁入 API 工具域，此行仅用于回退）',
               NULL, true, '1', '{}'::jsonb, 'web_search', true
        WHERE NOT EXISTS (
            SELECT 1 FROM public_ai_feature_config WHERE feature_key = 'web_search'
        )
        """
    )
