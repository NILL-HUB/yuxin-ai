"""用户ID 可自行编辑（扩容 + 记录修改时间）

背景（2026-12-11 产品口径）：
> 用户 ID 可以自己编辑，仅支持数字；长度上限 32 位；用户 ID 不可重复；
> 首次注册随机；一个月只能改一次。账号 ID 隐藏不显示；admin 端同时显示两者。

`account.user_no` 原为 8 位随机数字（`String(16)`）。可编辑后放宽到 6~32 位，
需要同步扩列；「一个月只能改一次」按北京时间自然月判定，需要记录上次修改时间。

Revision ID: u8s9e0r1n2o3
Revises: zd4e5f6a7b8c
Create Date: 2026-12-11
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "u8s9e0r1n2o3"
down_revision = "zd4e5f6a7b8c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 用户可编辑的 user_no 最长 32 位；唯一索引 account_user_no_uidx 保持不动
    op.alter_column(
        "account",
        "user_no",
        existing_type=sa.String(length=16),
        type_=sa.String(length=32),
        existing_nullable=False,
        existing_server_default=sa.text("''::character varying"),
    )
    # 上次修改用户ID的时间（UTC naive，与项目其它 DateTime 一致）；NULL = 从未改过
    op.add_column(
        "account",
        sa.Column("user_no_changed_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("account", "user_no_changed_at")
    # 回滚可能因超长数据失败：先按需人工缩短，再执行降级
    op.alter_column(
        "account",
        "user_no",
        existing_type=sa.String(length=32),
        type_=sa.String(length=16),
        existing_nullable=False,
        existing_server_default=sa.text("''::character varying"),
    )
