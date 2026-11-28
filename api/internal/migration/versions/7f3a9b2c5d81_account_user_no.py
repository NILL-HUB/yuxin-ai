"""account 增加 8 位用户ID（可替代中文用户名登录）

Revision ID: 7f3a9b2c5d81
Revises: 39b119e69a93
Create Date: 2026-11-29

背景：用户名允许中文后，部分用户输入中文成本较高；为每个账号分配唯一 8 位数字
``user_no``，登录时与用户名等价。迁移对存量账号回填，回填时同时避开已有用户名，
防止历史纯数字用户名与新用户ID产生登录歧义。
"""

from __future__ import annotations

import secrets

import sqlalchemy as sa
from alembic import op

revision = "7f3a9b2c5d81"
down_revision = "39b119e69a93"
branch_labels = None
depends_on = None


def _new_user_no(existing: set[str], taken_usernames: set[str]) -> str:
    while True:
        candidate = str(10_000_000 + secrets.randbelow(90_000_000))
        if candidate in existing or candidate in taken_usernames:
            continue
        existing.add(candidate)
        return candidate


def upgrade() -> None:
    op.add_column(
        "account",
        sa.Column("user_no", sa.String(length=16), nullable=False, server_default=sa.text("''")),
    )
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, username FROM account")).fetchall()
    existing = {
        str(row[0])
        for row in bind.execute(
            sa.text("SELECT user_no FROM account WHERE user_no <> ''")
        ).fetchall()
    }
    taken_usernames = {
        str(row[1] or "").strip().lower() for row in rows if str(row[1] or "").strip()
    }
    for row in rows:
        bind.execute(
            sa.text("UPDATE account SET user_no = :user_no WHERE id = :account_id"),
            {"user_no": _new_user_no(existing, taken_usernames), "account_id": row[0]},
        )
    op.create_index("account_user_no_uidx", "account", ["user_no"], unique=True)


def downgrade() -> None:
    op.drop_index("account_user_no_uidx", table_name="account")
    op.drop_column("account", "user_no")
