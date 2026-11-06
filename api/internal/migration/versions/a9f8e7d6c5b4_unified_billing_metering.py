"""统一计费计量：资源计量单位 + 计费事件归属字段

Revision ID: a9f8e7d6c5b4
Revises: f4a5b6c7d8e9

- `model_pool_config.billing_unit`：按量计价单位（call/second/image/minute 等），
  数字人按秒计费时设为 second；历史行统一回填 call。
- `billing_usage_event` 补归属字段：account_id（扣谁的算力）、resource_id（哪个资源行）、
  resource_kind（资源类型，用于模型/API 两分区聚合）、tool_name（具体工具名，便于排查）。
"""
from alembic import op
import sqlalchemy as sa


revision = "a9f8e7d6c5b4"
down_revision = "f4a5b6c7d8e9"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "model_pool_config",
        sa.Column("billing_unit", sa.String(32), nullable=False, server_default="call"),
    )
    op.add_column("billing_usage_event", sa.Column("account_id", sa.UUID(), nullable=True))
    op.add_column("billing_usage_event", sa.Column("resource_id", sa.String(64), nullable=True))
    op.add_column(
        "billing_usage_event",
        sa.Column(
            "resource_kind",
            sa.String(32),
            nullable=False,
            server_default=sa.text("''::character varying"),
        ),
    )
    op.add_column(
        "billing_usage_event",
        sa.Column(
            "tool_name",
            sa.String(128),
            nullable=False,
            server_default=sa.text("''::character varying"),
        ),
    )
    op.create_index("billing_usage_event_account_idx", "billing_usage_event", ["account_id"])
    op.create_index("billing_usage_event_resource_idx", "billing_usage_event", ["resource_id"])


def downgrade():
    op.drop_index("billing_usage_event_resource_idx", table_name="billing_usage_event")
    op.drop_index("billing_usage_event_account_idx", table_name="billing_usage_event")
    op.drop_column("billing_usage_event", "tool_name")
    op.drop_column("billing_usage_event", "resource_kind")
    op.drop_column("billing_usage_event", "resource_id")
    op.drop_column("billing_usage_event", "account_id")
    op.drop_column("model_pool_config", "billing_unit")
