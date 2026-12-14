"""工具计费开关移出公共 AI 目录

Revision ID: b4c5d6e7f8a9
Revises: u8s9e0r1n2o3
Create Date: 2026-12-14

用户口径（2026-12-14）：
「把工具相关的、不该出现在公共 AI 配置里面的移走；因为这是两套实现，
只用 API 工具管理里面的就可以了」。

这些 feature_key 只被计费链路读取（`feature_billable`），不经过
`get_feature_model`；它们此前被登记进 `_BUILTIN_FEATURES`，导致公共 AI
配置页出现工具卡片、并被「一键配置」误绑模型。

本迁移只做数据归位（不删行、不改 billable，计费闸门保持生效）：
- `model_type` 改为 `billing`（一键配置/模型下拉天然跳过）；
- 清空历史上误绑的 `model_config_id`（运行时从不读取）。
"""

from alembic import op


revision = "b4c5d6e7f8a9"
down_revision = "u8s9e0r1n2o3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE public_ai_feature_config "
        "SET model_type = 'billing', model_config_id = NULL "
        "WHERE feature_key IN ('builtin_tool', 'mcp_tool', 'skill_run', 'api_tool')"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE public_ai_feature_config "
        "SET model_type = CASE "
        "  WHEN feature_key = 'api_tool' THEN 'api_tool' "
        "  ELSE 'chat' END "
        "WHERE feature_key IN ('builtin_tool', 'mcp_tool', 'skill_run', 'api_tool')"
    )
