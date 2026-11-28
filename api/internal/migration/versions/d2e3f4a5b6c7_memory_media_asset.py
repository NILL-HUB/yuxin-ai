"""多模态记忆资产表（原文保真层，2026-11-28）

记忆正文只放摘要参与召回；图片完整描述、音频全文转写、视频时间轴放本表，
由 ``media_memory_read`` 工具按需读取。把全文塞进 user_memory.content 会
撑大召回上下文，且无法按时间段查询。

Revision ID: d2e3f4a5b6c7
Revises: v2d5e6f7a8b9
"""

from __future__ import annotations

from alembic import op

revision = "d2e3f4a5b6c7"
down_revision = "v2d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS memory_media_asset (
            id uuid NOT NULL DEFAULT uuid_generate_v4(),
            owner_account_id uuid NULL REFERENCES account(id),
            owner_type varchar(16) NOT NULL DEFAULT 'user',
            owner_admin_user_id uuid NULL REFERENCES admin_user(id),
            owner_agent_id uuid NULL REFERENCES admin_agent(id),
            memory_id uuid NULL REFERENCES user_memory(id) ON DELETE SET NULL,
            kind varchar(16) NOT NULL DEFAULT 'image',
            url text NOT NULL DEFAULT '',
            duration_sec double precision NULL,
            summary text NOT NULL DEFAULT '',
            detail_text text NOT NULL DEFAULT '',
            transcript text NOT NULL DEFAULT '',
            timeline jsonb NOT NULL DEFAULT '[]'::jsonb,
            created_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
            CONSTRAINT pk_memory_media_asset_id PRIMARY KEY (id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS memory_media_asset_owner_idx "
        "ON memory_media_asset (owner_account_id, created_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS memory_media_asset_memory_idx "
        "ON memory_media_asset (memory_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS memory_media_asset")
