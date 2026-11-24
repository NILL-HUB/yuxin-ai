"""定时任务上下文模式：context_mode + target_conversation_id

背景（2026-11-24，用户提出）：定时任务此前每次执行都用 `_create_schedule_conversation`
新建会话，上下文完全不延续——巡检类任务每天从零开始，「帮我盯着并汇报到这个会话」
也无法落到指定会话。新增两列支持三种模式：

- isolated（默认）：每次执行新建独立会话（适合每日日报这类需要按次查看的）；
- reuse_task：首次执行后把会话 id 写回 target_conversation_id，后续复用同一会话
  （适合巡检/跟进类，上下文自然延续，靠 ContextOrchestrator 分段摘要防膨胀）；
- bound：创建任务时绑定到指定会话（target_conversation_id 由创建方给出，
  适合「在这个会话里继续盯」）。

模式由模型在创建任务时按用户意图选择（见 create_scheduled_task 工具参数）。

Revision ID: 9e2a4f6b8c1d
Revises: 7d3f9a1c5e2b
Create Date: 2026-11-24
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "9e2a4f6b8c1d"
down_revision = "7d3f9a1c5e2b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "schedule_task",
        sa.Column(
            "context_mode",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'isolated'::character varying"),
        ),
    )
    op.add_column(
        "schedule_task",
        sa.Column("target_conversation_id", postgresql.UUID(), nullable=True),
    )
    op.create_foreign_key(
        "fk_schedule_task_target_conversation_id",
        "schedule_task",
        "conversation",
        ["target_conversation_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_schedule_task_target_conversation_id", "schedule_task", type_="foreignkey"
    )
    op.drop_column("schedule_task", "target_conversation_id")
    op.drop_column("schedule_task", "context_mode")
