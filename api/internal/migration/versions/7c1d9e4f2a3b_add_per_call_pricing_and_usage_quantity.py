"""add per-call pricing and usage quantity

按次计价能力（模型池一等能力缺口补齐，2026-10-10）：
- model_pool_config: price_per_call / cost_per_call（元/次）—— 服务按次形态模型
  （image_generation / video_generation / tts / asr / ocr）与搜索供应商
  （model_type=web_search）；>0 时计价引擎走按次分支；
- billing_usage_event: quantity / unit（通用计量）—— 按次事件记 quantity=1、
  unit='call'/'image'，token 事件保持 input/output_tokens 口径不受影响。

计划：docs/superpowers/plans/2026-10-10-search-provider-federation.md §11

Revision ID: 7c1d9e4f2a3b
Revises: 0f1e2d3c4b5a
"""
from alembic import op
import sqlalchemy as sa

revision = "7c1d9e4f2a3b"
down_revision = "0f1e2d3c4b5a"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "model_pool_config",
        sa.Column("price_per_call", sa.Numeric(12, 6), nullable=False, server_default=sa.text("0.000000")),
    )
    op.add_column(
        "model_pool_config",
        sa.Column("cost_per_call", sa.Numeric(12, 6), nullable=False, server_default=sa.text("0.000000")),
    )
    op.add_column(
        "billing_usage_event",
        sa.Column("quantity", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "billing_usage_event",
        sa.Column("unit", sa.String(32), nullable=False, server_default=sa.text("''::character varying")),
    )


def downgrade():
    op.drop_column("billing_usage_event", "unit")
    op.drop_column("billing_usage_event", "quantity")
    op.drop_column("model_pool_config", "cost_per_call")
    op.drop_column("model_pool_config", "price_per_call")
