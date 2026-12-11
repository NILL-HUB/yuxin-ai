"""ai_video_job 增加出片时长与实际计费标记

需求（2026-12-03 计费全量核查）：视频生成按秒计价（模型池
`billing_unit=second`，Seedance 3.02 元/秒），但整条异步链路
**没有任何计费调用**——出片成功也从未扣费。

计费必须在出片成功后按**实际时长**落账（不能在提交时按请求时长扣，
失败即多收）。作业表需要记住：

- `duration_seconds`：供应商返回的实际时长（拿不到时回退请求时长）；
- `billing_charged`：是否已落账，保证轮询重试/多 worker 不会重复扣。

Revision ID: z8a9b0c1d2e3
Revises: 96a16bac7da4
"""

from alembic import op
import sqlalchemy as sa


revision = "z8a9b0c1d2e3"
down_revision = "96a16bac7da4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ai_video_job",
        sa.Column(
            "duration_seconds",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
            comment="出片实际时长（秒）；0=未知，计费回退请求时长",
        ),
    )
    op.add_column(
        "ai_video_job",
        sa.Column(
            "billing_charged",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
            comment="是否已按用量落账（幂等：轮询重试/多 worker 不重复扣）",
        ),
    )


def downgrade() -> None:
    op.drop_column("ai_video_job", "billing_charged")
    op.drop_column("ai_video_job", "duration_seconds")
