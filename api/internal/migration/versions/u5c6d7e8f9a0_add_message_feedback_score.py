"""message_feedback.score: 1-5 星评分

Revision ID: u5c6d7e8f9a0
Revises: t4b5c6d7e8f9
Create Date: 2026-10-25

用户页评价从「赞/踩」升级为「任务完成后的评价卡片」：
- `score` 1-5 星，任意分数都可写文字评价；
- `rating` 保留为派生值（1-2 negative / 3 neutral / 4-5 positive），
  既有 episode 回填与质量统计不需要改动口径；
- 旧数据（只有 rating、没有 score）继续兼容。

设计：docs/superpowers/specs/2026-10-25-platform-agent-lifecycle.md（评价系统一节）
"""
from alembic import op
import sqlalchemy as sa

revision = "u5c6d7e8f9a0"
down_revision = "t4b5c6d7e8f9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "message_feedback",
        sa.Column("score", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("message_feedback", "score")
