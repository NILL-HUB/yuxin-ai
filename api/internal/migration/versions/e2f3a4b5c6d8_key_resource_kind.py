"""KEY 行增加资源类型（权威字段，替代前端推断）

Revision ID: e2f3a4b5c6d8
Revises: b8c9d0e1f2a4
Create Date: 2026-11-05

Key 池里混有模型 / 搜索供应商 / API 工具三类凭证。此前前端靠 provider 前缀与
模型行反推类型，边界容易出错；本迁移把 `resource_kind` 落成 KEY 行自带字段，
创建时写入、列表直接返回，前端不再推断。
"""
from alembic import op
import sqlalchemy as sa


revision = "e2f3a4b5c6d8"
down_revision = "b8c9d0e1f2a4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "model_key_config",
        sa.Column(
            "resource_kind",
            sa.String(length=32),
            nullable=False,
            server_default="chat",
        ),
    )
    op.create_index(
        "ix_model_key_config_resource_kind",
        "model_key_config",
        ["resource_kind"],
    )
    # 回填：api_tool 前缀优先；其次按 model_id / provider 找模型行类型；兜底 chat
    op.execute(
        """
        UPDATE model_key_config AS k
        SET resource_kind = CASE
            WHEN k.provider LIKE 'api_tool:%' THEN 'api_tool'
            ELSE COALESCE(
                (SELECT m.model_type FROM model_pool_config AS m WHERE m.id::text = k.model_id LIMIT 1),
                (SELECT m2.model_type FROM model_pool_config AS m2 WHERE m2.provider = k.provider LIMIT 1),
                'chat'
            )
        END
        """
    )


def downgrade():
    op.drop_index("ix_model_key_config_resource_kind", table_name="model_key_config")
    op.drop_column("model_key_config", "resource_kind")
