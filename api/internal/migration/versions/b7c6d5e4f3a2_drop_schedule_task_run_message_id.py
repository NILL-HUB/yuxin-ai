"""清理 schedule_task_run.message_id 死列

Revision ID: b7c6d5e4f3a2
Revises: z1a2b3c4d5e6

背景：``schedule_task_run.message_id`` 自建表起就从未写入（全为 NULL），
执行结果与对话的关联已由 ``conversation.schedule_task_id`` 承担
（见迁移 c9d0e1f2a3b5 与 conversation_service 的分组查询）。
该列既无写入路径也无读取路径（schema dump / 前端均不消费），按死列清理。

回滚仅为结构还原；由于该列不承载数据，回滚后仍为空列。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b7c6d5e4f3a2"
down_revision = "z1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("schedule_task_run", schema=None) as batch_op:
        batch_op.drop_column("message_id")


def downgrade() -> None:
    with op.batch_alter_table("schedule_task_run", schema=None) as batch_op:
        batch_op.add_column(sa.Column("message_id", sa.UUID(), nullable=True))
