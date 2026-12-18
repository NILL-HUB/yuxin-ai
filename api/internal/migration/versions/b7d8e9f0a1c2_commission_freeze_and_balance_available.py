"""佣金冻结与可用余额拆分（7 天退款保障期，2026-12-19）

Revision ID: b7d8e9f0a1c2
Revises: e4c5d6e7f8a9
Create Date: 2026-12-19

- balance_account.frozen_balance：冻结佣金（不计入可消费/可提现的 balance）；
- balance_transaction.frozen_until：订单佣金冻结到订单支付 + 7 天退款窗口结束；
- balance_transaction.frozen_resolved_at：解冻或退款回扣完成时间（非空后不再参与解冻）。
"""
from alembic import op
import sqlalchemy as sa


revision = "b7d8e9f0a1c2"
down_revision = "e4c5d6e7f8a9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "balance_account",
        sa.Column("frozen_balance", sa.Numeric(12, 2), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("balance_transaction", sa.Column("frozen_until", sa.DateTime(), nullable=True))
    op.add_column("balance_transaction", sa.Column("frozen_resolved_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("balance_transaction", "frozen_resolved_at")
    op.drop_column("balance_transaction", "frozen_until")
    op.drop_column("balance_account", "frozen_balance")
