"""工具执行契约：治理策略表增加 timeout/执行模式/取消/并发字段

Revision ID: b7c9d1e3f5a7
Revises: 9e2a4f6b8c1d
Create Date: 2026-11-25

背景：工具超时/取消此前分散在代码常量（ToolRuntime 白名单/模块推断），管理员
无法调整，运维排查只能改代码。执行契约落库后由 ToolRuntime 按工具名读取；
NULL 表示沿用运行时默认策略（渐进演进，不需要一次性给 100+ 工具填值）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b7c9d1e3f5a7"
down_revision = "9e2a4f6b8c1d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tool_governance_policy",
        sa.Column("execution_mode", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "tool_governance_policy",
        sa.Column("timeout_kind", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "tool_governance_policy",
        sa.Column("timeout_ms", sa.Integer(), nullable=True),
    )
    op.add_column(
        "tool_governance_policy",
        sa.Column("cancellation_supported", sa.Boolean(), nullable=True),
    )
    op.add_column(
        "tool_governance_policy",
        sa.Column("max_concurrency", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tool_governance_policy", "max_concurrency")
    op.drop_column("tool_governance_policy", "cancellation_supported")
    op.drop_column("tool_governance_policy", "timeout_ms")
    op.drop_column("tool_governance_policy", "timeout_kind")
    op.drop_column("tool_governance_policy", "execution_mode")
