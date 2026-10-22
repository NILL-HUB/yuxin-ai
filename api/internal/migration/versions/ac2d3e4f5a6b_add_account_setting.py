"""add account_setting (theme + privacy pin)

Revision ID: ac2d3e4f5a6b
Revises: pc1e2f3a4b5c
Create Date: 2026-10-21

背景：主题此前只存 localStorage，换设备会回默认浅色；隐私密码没有任何服务端
承载。本迁移为每个账号提供一行设置（主题 + 隐私密码哈希/失败计数/锁定）。
"""
from alembic import op
import sqlalchemy as sa

revision = "ac2d3e4f5a6b"
down_revision = "pc1e2f3a4b5c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account_setting",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("theme", sa.String(length=32), nullable=True),
        sa.Column("privacy_pin_hash", sa.String(length=255), nullable=True),
        sa.Column("privacy_pin_salt", sa.String(length=255), nullable=True),
        sa.Column("privacy_pin_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("privacy_failed_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("privacy_locked_until", sa.DateTime(), nullable=True),
        sa.Column("privacy_pin_set_at", sa.DateTime(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_account_setting_account_id_account",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_account_setting_id"),
    )
    op.create_index(
        "account_setting_account_id_uidx",
        "account_setting",
        ["account_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("account_setting_account_id_uidx", table_name="account_setting")
    op.drop_table("account_setting")
