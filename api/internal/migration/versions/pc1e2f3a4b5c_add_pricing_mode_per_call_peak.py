"""add pricing_mode and per-call peak/valley prices

Revision ID: pc1e2f3a4b5c
Revises: n3c4d5e6f7a8
Create Date: 2026-10-21

背景：按次计价此前靠 price_per_call > 0 推断，管理端无法在“常规/单次”之间显式切换，
也无法配置按次的峰谷价。本迁移补 pricing_mode 与按次峰/谷字段，并把已有按次模型回填为 per_call。
"""
from alembic import op
import sqlalchemy as sa

revision = "pc1e2f3a4b5c"
down_revision = "n3c4d5e6f7a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_pool_config",
        sa.Column(
            "pricing_mode",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'token'::character varying"),
        ),
    )
    for column in (
        "peak_price_per_call",
        "peak_cost_per_call",
        "valley_price_per_call",
        "valley_cost_per_call",
    ):
        op.add_column(
            "model_pool_config",
            sa.Column(
                column,
                sa.Numeric(12, 6),
                nullable=False,
                server_default=sa.text("0.000000"),
            ),
        )
    op.execute("UPDATE model_pool_config SET pricing_mode = 'per_call' WHERE price_per_call > 0")


def downgrade() -> None:
    for column in (
        "valley_cost_per_call",
        "valley_price_per_call",
        "peak_cost_per_call",
        "peak_price_per_call",
        "pricing_mode",
    ):
        op.drop_column("model_pool_config", column)
