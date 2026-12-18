"""算力权益批次账本（按订单/来源拆分权益，2026-12-19）

Revision ID: 53f9751eba95
Revises: c230ae20d681
Create Date: 2026-12-19

新建 `credit_entitlement_lot`：
- 记录每笔算力发放（订单/卡密/运营调整/结算退回）的批次、所属池（quota/permanent）；
- `consumed_credits` 记录真实消费归属（退款折算按订单批次精确计算，不再用时间窗估算）；
- `remaining_credits` 记录当前剩余（退款只回收本订单批次剩余，不牵连其它订单/加油包）。
"""
from alembic import op
import sqlalchemy as sa


revision = "53f9751eba95"
down_revision = "c230ae20d681"
branch_labels = None
depends_on = None

_EMPTY = sa.text("''::character varying")


def upgrade() -> None:
    op.create_table(
        "credit_entitlement_lot",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.String(length=64), server_default=_EMPTY, nullable=False),
        sa.Column("source_id", sa.UUID(), nullable=True),
        sa.Column("pool", sa.String(length=16), server_default=sa.text("'permanent'::character varying"), nullable=False),
        sa.Column("granted_credits", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("consumed_credits", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("remaining_credits", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'active'::character varying"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_credit_entitlement_lot_id"),
    )
    op.create_index(
        "credit_entitlement_lot_account_pool_idx",
        "credit_entitlement_lot",
        ["account_id", "pool", "status"],
    )
    op.create_index(
        "credit_entitlement_lot_source_idx",
        "credit_entitlement_lot",
        ["source", "source_id"],
    )


def downgrade() -> None:
    op.drop_index("credit_entitlement_lot_source_idx", table_name="credit_entitlement_lot")
    op.drop_index("credit_entitlement_lot_account_pool_idx", table_name="credit_entitlement_lot")
    op.drop_table("credit_entitlement_lot")
