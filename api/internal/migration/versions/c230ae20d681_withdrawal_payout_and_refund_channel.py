"""提现收款信息、退款折算/渠道字段与存储扩容包默认套餐（2026-12-19）

Revision ID: c230ae20d681
Revises: d2f3a4b5c6d7
Create Date: 2026-12-19

- withdrawal_request：增加收款信息（持卡人姓名/银行卡号/开户行/手机号）与管理员打款备注；
- return_request：增加折算退款快照（已消耗算力/折算扣除/退款金额）与渠道退款结果字段；
- 种子一个默认的存储容量扩容包套餐（plan_type=storage_addon，含 storage_quota_gb=10 权益）。
"""
from alembic import op
import sqlalchemy as sa


revision = "c230ae20d681"
down_revision = "d2f3a4b5c6d7"
branch_labels = None
depends_on = None

_EMPTY = sa.text("''::character varying")


def upgrade() -> None:
    op.add_column("withdrawal_request", sa.Column("account_name", sa.String(64), nullable=False, server_default=_EMPTY))
    op.add_column("withdrawal_request", sa.Column("bank_card_no", sa.String(32), nullable=False, server_default=_EMPTY))
    op.add_column("withdrawal_request", sa.Column("bank_name", sa.String(128), nullable=False, server_default=_EMPTY))
    op.add_column("withdrawal_request", sa.Column("phone", sa.String(32), nullable=False, server_default=_EMPTY))
    op.add_column("withdrawal_request", sa.Column("payout_note", sa.String(256), nullable=False, server_default=_EMPTY))

    op.add_column("return_request", sa.Column("consumed_credits", sa.BigInteger(), nullable=False, server_default=sa.text("0")))
    op.add_column("return_request", sa.Column("deducted_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")))
    op.add_column("return_request", sa.Column("refund_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")))
    op.add_column("return_request", sa.Column("refund_channel", sa.String(32), nullable=False, server_default=_EMPTY))
    op.add_column("return_request", sa.Column("refund_no", sa.String(64), nullable=False, server_default=_EMPTY))
    op.add_column("return_request", sa.Column("channel_status", sa.String(32), nullable=False, server_default=_EMPTY))
    op.add_column("return_request", sa.Column("channel_message", sa.String(1024), nullable=False, server_default=_EMPTY))

    conn = op.get_bind()
    conn.execute(
        sa.text(
            "INSERT INTO plan "
            "(code, name, description, plan_type, price, status, sort_order, updated_at, created_at) "
            "SELECT 'storage_addon_10gb', '存储容量扩容包 10GB', "
            "'为知识库、文件中心与回收站增加 10GB 云端存储容量', 'storage_addon', 10.00, 'active', 100, "
            "CURRENT_TIMESTAMP(0), CURRENT_TIMESTAMP(0) "
            "WHERE NOT EXISTS (SELECT 1 FROM plan WHERE code = 'storage_addon_10gb')"
        )
    )
    conn.execute(
        sa.text(
            "INSERT INTO plan_entitlement (plan_id, feature_key, feature_value, value_type, updated_at, created_at) "
            "SELECT p.id, 'storage_quota_gb', '10', 'number', CURRENT_TIMESTAMP(0), CURRENT_TIMESTAMP(0) "
            "FROM plan p WHERE p.code = 'storage_addon_10gb' "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM plan_entitlement e "
            "  WHERE e.plan_id = p.id AND e.feature_key = 'storage_quota_gb'"
            ")"
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    plan_id = conn.execute(
        sa.text("SELECT id FROM plan WHERE code = 'storage_addon_10gb'")
    ).scalar()
    if plan_id is not None:
        has_orders = conn.execute(
            sa.text("SELECT 1 FROM purchase_order WHERE plan_id = :plan_id LIMIT 1"),
            {"plan_id": plan_id},
        ).first()
        if has_orders is None:
            conn.execute(
                sa.text("DELETE FROM plan_entitlement WHERE plan_id = :plan_id"),
                {"plan_id": plan_id},
            )
            conn.execute(sa.text("DELETE FROM plan WHERE id = :plan_id"), {"plan_id": plan_id})

    op.drop_column("return_request", "channel_message")
    op.drop_column("return_request", "channel_status")
    op.drop_column("return_request", "refund_no")
    op.drop_column("return_request", "refund_channel")
    op.drop_column("return_request", "refund_amount")
    op.drop_column("return_request", "deducted_amount")
    op.drop_column("return_request", "consumed_credits")

    op.drop_column("withdrawal_request", "payout_note")
    op.drop_column("withdrawal_request", "phone")
    op.drop_column("withdrawal_request", "bank_name")
    op.drop_column("withdrawal_request", "bank_card_no")
    op.drop_column("withdrawal_request", "account_name")
