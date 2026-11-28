"""分身版本补齐用户可见元数据快照

一键回滚必须把名称/简介/图标/知识库/开场白一起恢复到目标版本，
否则会出现「运行时回到 v1、市场仍显示 v2 名字」的版本错位。

- 历史版本无名称快照：按当前 App 元数据回填（仅一次迁移，无法还原当时名字）；
- 已发布版本的知识库/开场白按对应 app_config_version 快照回填；
- 草稿/待审版本按当前草稿配置回填。

Revision ID: v2d5e6f7a8b9
Revises: v2c3d4e5f6a7
"""

from alembic import op

revision = "v2d5e6f7a8b9"
down_revision = "v2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE persona_version "
        "ADD COLUMN IF NOT EXISTS name VARCHAR(255) NOT NULL DEFAULT ''"
    )
    op.execute(
        "ALTER TABLE persona_version "
        "ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT ''"
    )
    op.execute(
        "ALTER TABLE persona_version "
        "ADD COLUMN IF NOT EXISTS icon TEXT NOT NULL DEFAULT ''"
    )
    op.execute(
        "ALTER TABLE persona_version "
        "ADD COLUMN IF NOT EXISTS knowledge_base_ids JSONB NOT NULL DEFAULT '[]'::jsonb"
    )
    op.execute(
        "ALTER TABLE persona_version "
        "ADD COLUMN IF NOT EXISTS opening_statement TEXT NOT NULL DEFAULT ''"
    )
    op.execute(
        "ALTER TABLE persona_version "
        "ADD COLUMN IF NOT EXISTS opening_questions JSONB NOT NULL DEFAULT '[]'::jsonb"
    )

    # 名称/简介/图标：历史版本没有快照，只能按当前 App 元数据回填一次。
    op.execute(
        """
        UPDATE persona_version pv
        SET name = a.name,
            description = a.description,
            icon = a.icon
        FROM persona_listing pl
        JOIN app a ON a.id = pl.app_id
        WHERE pv.listing_id = pl.id
        """
    )

    # 已发布版本：按发布时的 AppConfigVersion 快照回填，保证历史版本语义正确。
    op.execute(
        """
        UPDATE persona_version pv
        SET knowledge_base_ids = cfg.knowledge_base_ids,
            opening_statement = cfg.opening_statement,
            opening_questions = cfg.opening_questions
        FROM app_config_version cfg
        WHERE pv.app_config_version_id = cfg.id
        """
    )

    # 草稿/待审版本：按当前草稿配置回填。
    op.execute(
        """
        UPDATE persona_version pv
        SET knowledge_base_ids = cfg.knowledge_base_ids,
            opening_statement = cfg.opening_statement,
            opening_questions = cfg.opening_questions
        FROM persona_listing pl
        JOIN LATERAL (
            SELECT v.knowledge_base_ids, v.opening_statement, v.opening_questions
            FROM app_config_version v
            WHERE v.app_id = pl.app_id AND v.config_type = 'draft'
            ORDER BY v.version ASC
            LIMIT 1
        ) cfg ON TRUE
        WHERE pv.listing_id = pl.id
          AND pv.app_config_version_id IS NULL
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE persona_version DROP COLUMN IF EXISTS opening_questions")
    op.execute("ALTER TABLE persona_version DROP COLUMN IF EXISTS opening_statement")
    op.execute("ALTER TABLE persona_version DROP COLUMN IF EXISTS knowledge_base_ids")
    op.execute("ALTER TABLE persona_version DROP COLUMN IF EXISTS icon")
    op.execute("ALTER TABLE persona_version DROP COLUMN IF EXISTS description")
    op.execute("ALTER TABLE persona_version DROP COLUMN IF EXISTS name")
