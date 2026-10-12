"""add schedule task link to conversation

Revision ID: c9d0e1f2a3b5
Revises: b8c9d0e1f2a3
Create Date: 2026-10-12 00:00:00.000000

给 `conversation` 补定时任务归属，支撑「会话列表按任务聚合 + 展开日期 + 点进某次
执行看上下文」。

背景：每次定时任务执行都会新建一条 `invoke_from='schedule'` 的会话，但**会话与
任务之间没有任何关联**——`schedule_task_run.message_id` 列存在却从未写入（全为
NULL），也没有 `conversation_id`；`conversation` 也没有任务字段。于是：
- 会话列表只能把每次执行**逐条**展示，无法聚合到任务；
- 无法判断某条会话是否来自**单次任务**（而单次任务不应进列表）。

两列各自的必要性：
- ``schedule_task_id``：聚合与"点进任务"的主键（活跃任务可 JOIN 取名称/频率）；
- ``schedule_trigger_type``：**触发类型快照**。单次任务执行后任务与运行记录会被
  **物理删除**（回收站 7 天），届时 JOIN 不到任务、无法再判断来源类型；快照让
  会话自包含。

历史数据**不回溯**：既有 270 条 schedule 会话的这两列为 NULL，聚合查询显式要求
``schedule_task_id IS NOT NULL``，因此它们自然不进聚合列表（数据保留、不删除）。

索引 ``conversation_schedule_task_idx`` 服务聚合查询（按 账号 + 来源 + 任务 分组）。
"""
from alembic import op
import sqlalchemy as sa

revision = "c9d0e1f2a3b5"
down_revision = "b8c9d0e1f2a3"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "conversation",
        sa.Column("schedule_task_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "conversation",
        sa.Column("schedule_trigger_type", sa.String(length=32), nullable=True),
    )
    op.create_index(
        "conversation_schedule_task_idx",
        "conversation",
        ["created_by", "invoke_from", "schedule_task_id"],
    )


def downgrade():
    op.drop_index("conversation_schedule_task_idx", table_name="conversation")
    op.drop_column("conversation", "schedule_trigger_type")
    op.drop_column("conversation", "schedule_task_id")
