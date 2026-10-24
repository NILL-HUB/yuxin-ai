"""quality signal facts: message outcome + task_episode

Revision ID: p4e5f6a7b8c9
Revises: n1a2b3c4d5e6
Create Date: 2026-10-24

质量信号事实层（P0）：
- `message.outcome` / `message.end_reason`：为「解决了 / 失败 / 放弃」提供显式终态，
  不再靠「status 不是 error + answer 非空」推断。`status` 语义保持「流式状态」不变。
- `task_episode`：一次用户请求 → 最终交付的聚合单元，承载 Agent 版本锚点、
  过程统计与规则归因，是后续同类任务成功率与自进化提案的数据源。

设计：docs/superpowers/plans/2026-10-24-quality-signal-layer-p0.md
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "p4e5f6a7b8c9"
down_revision = "n1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "message",
        sa.Column("outcome", sa.String(length=32), nullable=False, server_default=sa.text("'pending'")),
    )
    op.add_column(
        "message",
        sa.Column("end_reason", sa.String(length=64), nullable=False, server_default=sa.text("''")),
    )

    op.create_table(
        "task_episode",
        sa.Column("id", UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("account_id", UUID(), nullable=False),
        sa.Column("conversation_id", UUID(), nullable=False),
        sa.Column("message_id", UUID(), nullable=False),
        sa.Column("app_id", UUID(), nullable=True),
        sa.Column("app_config_id", UUID(), nullable=True),
        sa.Column("invoke_from", sa.String(length=64), nullable=False, server_default=sa.text("''")),
        sa.Column("task_category", sa.String(length=64), nullable=False, server_default=sa.text("''")),
        sa.Column("task_signature", sa.String(length=255), nullable=False, server_default=sa.text("''")),
        sa.Column("outcome", sa.String(length=32), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("end_reason", sa.String(length=64), nullable=False, server_default=sa.text("''")),
        sa.Column("attribution", sa.String(length=32), nullable=False, server_default=sa.text("''")),
        sa.Column("tool_calls", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("tool_failures", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("tool_blocked", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("subtask_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("subtask_failed", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_token_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_price", sa.Numeric(precision=10, scale=7), nullable=False, server_default=sa.text("0.0")),
        sa.Column("user_reaction", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("query_excerpt", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.PrimaryKeyConstraint("id", name="pk_task_episode_id"),
    )
    op.create_index(
        "task_episode_message_id_uniq", "task_episode", ["message_id"], unique=True
    )
    op.create_index(
        "task_episode_account_created_idx", "task_episode", ["account_id", "created_at"]
    )
    op.create_index(
        "task_episode_outcome_created_idx", "task_episode", ["outcome", "created_at"]
    )
    op.create_index(
        "task_episode_category_created_idx", "task_episode", ["task_category", "created_at"]
    )
    op.create_index("task_episode_signature_idx", "task_episode", ["task_signature"])


def downgrade() -> None:
    op.drop_index("task_episode_signature_idx", table_name="task_episode")
    op.drop_index("task_episode_category_created_idx", table_name="task_episode")
    op.drop_index("task_episode_outcome_created_idx", table_name="task_episode")
    op.drop_index("task_episode_account_created_idx", table_name="task_episode")
    op.drop_index("task_episode_message_id_uniq", table_name="task_episode")
    op.drop_table("task_episode")

    op.drop_column("message", "end_reason")
    op.drop_column("message", "outcome")
