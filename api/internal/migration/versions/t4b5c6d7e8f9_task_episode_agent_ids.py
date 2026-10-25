"""task_episode.agent_ids: 记录参与执行的子 Agent

Revision ID: t4b5c6d7e8f9
Revises: s3a4b5c6d7e8
Create Date: 2026-10-25

免审批进化的质量门禁需要按「这个 Agent 执行过的任务」统计解决率/失败率；
此前 task_episode 只有宿主 app_id，子代理身份没有落库。

设计：docs/superpowers/specs/2026-10-25-platform-agent-lifecycle.md
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "t4b5c6d7e8f9"
down_revision = "s3a4b5c6d7e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "task_episode",
        sa.Column("agent_ids", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("task_episode", "agent_ids")
