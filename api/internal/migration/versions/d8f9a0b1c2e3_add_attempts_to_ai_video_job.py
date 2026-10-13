"""add attempts to ai_video_job

下载阶段的重试预算：百炼侧已出片（`succeeded`）后，`bl video download` 仍可能因网络抖动
失败。此前失败会一直抛异常 → 作业停在非终态被每分钟重试，直到 3 小时超期才通知用户
（实测：参数写错时每 60s 重试一次、用户要等 3 小时才收到失败）。现在按次数收敛：
每次下载失败记 `attempts += 1`，达到上限即置 `failed` 并通知，错误原因如实回告。

Revision ID: d8f9a0b1c2e3
Revises: c7e8f9a0b1d2
Create Date: 2026-10-13
"""

from alembic import op
import sqlalchemy as sa

revision = "d8f9a0b1c2e3"
down_revision = "c7e8f9a0b1d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ai_video_job",
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )


def downgrade() -> None:
    op.drop_column("ai_video_job", "attempts")
