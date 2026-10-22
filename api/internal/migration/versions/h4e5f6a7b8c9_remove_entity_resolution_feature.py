"""remove memory_entity_resolution feature (EntityResolver 已删除)

Revision ID: h4e5f6a7b8c9
Revises: a3d4e5f6b7c8
Create Date: 2026-10-22

背景：实体消解器经批量评估判定「当前形态不应接入」（实体无向量、名称误报高），
已删除代码与 DI 绑定；对应公共 AI 功能配置行不再有消费方，按「只增不删」规则
显式清理，避免 admin 页残留一个无实际功能的配置项。
"""
from alembic import op
import sqlalchemy as sa

revision = "h4e5f6a7b8c9"
down_revision = "a3d4e5f6b7c8"
branch_labels = None
depends_on = None

FEATURE_KEY = "memory_entity_resolution"


def upgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM public_ai_feature_config WHERE feature_key = :key"
        ).bindparams(key=FEATURE_KEY)
    )


def downgrade() -> None:
    # 不恢复：功能代码已删除，恢复配置行没有消费方。
    pass
