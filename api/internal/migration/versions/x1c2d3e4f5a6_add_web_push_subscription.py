"""Web Push 订阅表

Revision ID: x1c2d3e4f5a6
Revises: p0a1b2c3d4e5
Create Date: 2026-11-14

新增 `web_push_subscription`：浏览器/系统推送的订阅三元组（endpoint + p256dh +
auth），与原生推送的 device_token 模型分离。唯一键用 `(account_id, endpoint_hash)`
（endpoint 是长 URL，直接做唯一索引既超长又不稳定）。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "x1c2d3e4f5a6"
down_revision = "p0a1b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "web_push_subscription",
        sa.Column("id", postgresql.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("account_id", postgresql.UUID(), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("endpoint_hash", sa.String(64), nullable=False),
        sa.Column("p256dh", sa.String(512), nullable=False),
        sa.Column("auth", sa.String(256), nullable=False),
        sa.Column("user_agent", sa.String(1024), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("platform", sa.String(32), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("failure_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error", sa.Text(), server_default=sa.text("''::text"), nullable=False),
        sa.Column("last_success_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_web_push_subscription_id"),
        sa.UniqueConstraint(
            "account_id", "endpoint_hash", name="uq_web_push_subscription_account_endpoint"
        ),
    )
    op.create_index(
        "web_push_subscription_account_active_idx",
        "web_push_subscription",
        ["account_id", "active"],
    )


def downgrade() -> None:
    op.drop_index("web_push_subscription_account_active_idx", table_name="web_push_subscription")
    op.drop_table("web_push_subscription")
