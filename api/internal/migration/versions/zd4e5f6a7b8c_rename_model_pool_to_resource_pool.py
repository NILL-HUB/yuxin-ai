"""重命名 model_pool_config → resource_pool_config（统一资源池语义）

背景（2026-12-10，用户口径）：
> 「为什么价格会挂载模型的工具资源表上，不能做个 tools 自己的独立资源表吗？」

核实结论：`model_pool_config` 承载的**不只是模型** —— 39 行里 21 行是非 chat 资源
（image/video/tts/asr/ocr/visual_embedding/digital_human/web_search/api_tool），
`scope` 全为 `platform`；API 工具的「资源行」从设计起就落在本表
（`api_tool_resource_service` 头注释可证）。它是**平台统一资源池**，只是表名沿用了
「模型池」的历史命名，导致「工具价格挂在模型表上」的观感。

计费内核 `PricingEngine` 只认这一张资源表（`billing_usage_event.resource_id` 是它的
外键语义），拆表会让账单/对账/调账/毛利全链路分叉 —— 因此选择**重命名 + 语义收敛**，
而不是拆出第二套计费套件。

本迁移只改表名：
- 表 `model_pool_config` → `resource_pool_config`
- 索引/约束名保持原样（PG 的 rename table 不会重命名它们；功能无影响，避免大范围 DDL）

历史迁移文件中的 `model_pool_config` 保持不动（历史即历史）；新代码统一使用
`ResourcePoolConfig`（`ModelPoolConfig` 保留为兼容别名，收编计划见
docs/superpowers/plans/2026-12-10-search-tool-domain.md）。

Revision ID: zd4e5f6a7b8c
Revises: zd1e2f3a4b5c
Create Date: 2026-12-10
"""
from __future__ import annotations

from alembic import op

revision = "zd4e5f6a7b8c"
down_revision = "zd1e2f3a4b5c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("model_pool_config", "resource_pool_config")


def downgrade() -> None:
    op.rename_table("resource_pool_config", "model_pool_config")
