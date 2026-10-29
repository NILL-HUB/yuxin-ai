"""remove legacy ENABLE_AUTO_DEEP_THINKING flag

Revision ID: ce25023b57e8
Revises: a8f3c2d1b7e9
Create Date: 2026-10-29

推理强度已由 Conductor 的 reasoning_effort 统一决策；旧布尔开关只会在决策后
把 high/max 强制压成 low，属于第二套决策层，删除。
"""
from alembic import op
import sqlalchemy as sa

revision = "ce25023b57e8"
down_revision = "a8f3c2d1b7e9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM orchestration_feature_flag WHERE code = 'ENABLE_AUTO_DEEP_THINKING'"
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            INSERT INTO orchestration_feature_flag
                (code, name, description, enabled, risk_level, fallback_behavior)
            VALUES
                ('ENABLE_AUTO_DEEP_THINKING', 'Auto reasoning effort',
                 'Allow the router to raise reasoning effort automatically (disable to cap at low)',
                 true, 'medium', 'cap_reasoning_effort_at_low')
            ON CONFLICT (code) DO NOTHING
            """
        )
    )
