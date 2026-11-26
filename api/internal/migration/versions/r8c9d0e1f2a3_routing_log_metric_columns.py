"""routing_log 增加指标冗余列与 created_at 索引

背景（2026-11-26 实测）：管理端「路由质量」页刷新慢，EXPLAIN 显示瓶颈是
routing_decision JSONB 的 TOAST 解压（861 行 358ms，0.42ms/行，**线性于行数**），
而纯列聚合只要 0.95ms；同时 created_at 没有索引，时间窗查询无法走索引。

本迁移为指标计算冗余出 4 个标量列（写入时填），让看板查询完全不触碰 JSONB：
task_type / agent_pool / tool_pool / model_name；并补 created_at 索引。
历史数据由一次性回填脚本填充（见 api/scripts/backfill_routing_log_metrics.py）。

Revision ID: r8c9d0e1f2a3
Revises: b7c9d1e3f5a7
"""

import sqlalchemy as sa
from alembic import op

revision = "r8c9d0e1f2a3"
down_revision = "b7c9d1e3f5a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "routing_log",
        sa.Column("task_type", sa.String(64), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "routing_log",
        sa.Column("agent_pool", sa.String(128), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "routing_log",
        sa.Column("tool_pool", sa.String(128), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "routing_log",
        sa.Column("model_name", sa.String(128), nullable=False, server_default=sa.text("''")),
    )
    op.create_index("ix_routing_log_created_at", "routing_log", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_routing_log_created_at", table_name="routing_log")
    op.drop_column("routing_log", "model_name")
    op.drop_column("routing_log", "tool_pool")
    op.drop_column("routing_log", "agent_pool")
    op.drop_column("routing_log", "task_type")
