"""account_setting 增加 ai_watermark（生成内容是否带 AI 水印）

Revision ID: 3481ca99cffc
Revises: d3e4f5a6b7c8
Create Date: 2026-12-03

需求（2026-12-03 用户反馈）：图片生成默认带上「AI生成」水印，商业海报素材
不能用。做成用户端开关、**默认关闭**——用户要的是可直接使用的成品，
水印只在用户主动要求合规声明时才打开。
"""

from alembic import op
import sqlalchemy as sa


revision = "3481ca99cffc"
down_revision = "d3e4f5a6b7c8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "account_setting",
        sa.Column(
            "ai_watermark",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
            comment="生成内容是否附 AI 水印（默认关闭，商业素材不应带水印）",
        ),
    )


def downgrade() -> None:
    op.drop_column("account_setting", "ai_watermark")
