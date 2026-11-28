"""合伙人分身（Persona）数据表

- persona_listing：分身市场状态（与 app 1:1）
- persona_version：发布快照（方法论/能力包/价格）
- persona_capability：面向用户的能力包目录
- persona_call：调用记录（计费/质量/防刷）
- persona_review：审核记录

Revision ID: v2a3b4c5d6e7
Revises: u1f2a3b4c5d6
"""

from alembic import op

revision = "v2a3b4c5d6e7"
down_revision = "u1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS persona_listing (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            app_id UUID NOT NULL REFERENCES app(id),
            creator_account_id UUID NOT NULL REFERENCES account(id),
            status VARCHAR(32) NOT NULL DEFAULT 'draft',
            visibility VARCHAR(32) NOT NULL DEFAULT 'cold',
            price_credits INTEGER NOT NULL DEFAULT 0,
            quality_score DOUBLE PRECISION NOT NULL DEFAULT 70.0,
            total_calls INTEGER NOT NULL DEFAULT 0,
            total_revenue_credits INTEGER NOT NULL DEFAULT 0,
            current_version INTEGER NOT NULL DEFAULT 0,
            review_note TEXT NOT NULL DEFAULT '',
            published_at TIMESTAMP WITHOUT TIME ZONE,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_persona_listing_app_id UNIQUE (app_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS persona_listing_creator_idx "
        "ON persona_listing (creator_account_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS persona_listing_status_idx "
        "ON persona_listing (status)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS persona_listing_visibility_idx "
        "ON persona_listing (visibility)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS persona_version (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            listing_id UUID NOT NULL REFERENCES persona_listing(id),
            version INTEGER NOT NULL DEFAULT 1,
            app_config_version_id UUID,
            methodology JSONB NOT NULL DEFAULT '{}'::jsonb,
            capabilities JSONB NOT NULL DEFAULT '[]'::jsonb,
            skills JSONB NOT NULL DEFAULT '[]'::jsonb,
            workflows JSONB NOT NULL DEFAULT '[]'::jsonb,
            price_credits INTEGER NOT NULL DEFAULT 0,
            status VARCHAR(32) NOT NULL DEFAULT 'draft',
            changelog TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            published_at TIMESTAMP WITHOUT TIME ZONE,
            CONSTRAINT uq_persona_version_listing_version UNIQUE (listing_id, version)
        )
        """
    )
    op.execute(
        "ALTER TABLE persona_version ADD COLUMN IF NOT EXISTS skills JSONB NOT NULL DEFAULT '[]'::jsonb"
    )
    op.execute(
        "ALTER TABLE persona_version ADD COLUMN IF NOT EXISTS workflows JSONB NOT NULL DEFAULT '[]'::jsonb"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS persona_version_listing_idx "
        "ON persona_version (listing_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS persona_version_status_idx "
        "ON persona_version (status)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS persona_capability (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            key VARCHAR(64) NOT NULL,
            name VARCHAR(128) NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            icon VARCHAR(64) NOT NULL DEFAULT '',
            tools JSONB NOT NULL DEFAULT '[]'::jsonb,
            risk_level VARCHAR(16) NOT NULL DEFAULT 'safe',
            allowed_for_persona BOOLEAN NOT NULL DEFAULT TRUE,
            enabled BOOLEAN NOT NULL DEFAULT TRUE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_persona_capability_key UNIQUE (key)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS persona_capability_enabled_idx "
        "ON persona_capability (enabled)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS persona_call (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            listing_id UUID NOT NULL REFERENCES persona_listing(id),
            version_id UUID,
            caller_account_id UUID NOT NULL REFERENCES account(id),
            status VARCHAR(16) NOT NULL DEFAULT 'success',
            credits_charged INTEGER NOT NULL DEFAULT 0,
            creator_credits INTEGER NOT NULL DEFAULT 0,
            latency_ms INTEGER NOT NULL DEFAULT 0,
            rating INTEGER NOT NULL DEFAULT 0,
            query_preview TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS persona_call_listing_created_idx "
        "ON persona_call (listing_id, created_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS persona_call_caller_created_idx "
        "ON persona_call (caller_account_id, created_at)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS persona_review (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            listing_id UUID NOT NULL REFERENCES persona_listing(id),
            version_id UUID,
            stage VARCHAR(16) NOT NULL DEFAULT 'auto',
            decision VARCHAR(16) NOT NULL DEFAULT 'pending',
            reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
            reviewer_admin_id UUID,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS persona_review_listing_idx "
        "ON persona_review (listing_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS persona_review")
    op.execute("DROP TABLE IF EXISTS persona_call")
    op.execute("DROP TABLE IF EXISTS persona_capability")
    op.execute("DROP TABLE IF EXISTS persona_version")
    op.execute("DROP TABLE IF EXISTS persona_listing")
