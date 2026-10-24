"""pool governance consolidation: drop agent_pool_config and sub_pool.default_enabled

Revision ID: o2b3c4d5e6f7
Revises: n1a2b3c4d5e6
Create Date: 2026-10-24

- `agent_pool_config` 是只写不读的部署台账（运行时候选收集不消费其 enabled/health），
  Agent 路由字段已统一由 `App.agent_metadata` 承载；删除该表。
- `sub_pool_definition.default_enabled` 没有任何运行时读取点；删除该列。

downgrade 只重建空表/空列，不恢复已删除的 4 行描述性 metadata。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "o2b3c4d5e6f7"
down_revision = "n1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 历史 allowed_pools 混入了 builtin/workflow 等非 Agent 池值；收敛为当前启用 Agent 池。
    op.execute(
        """
        UPDATE tool_governance_policy AS p
        SET allowed_pools = COALESCE(
            (
                SELECT jsonb_agg(value)
                FROM jsonb_array_elements_text(p.allowed_pools) AS value
                WHERE value IN (
                    SELECT name
                    FROM sub_pool_definition
                    WHERE pool_type = 'agent' AND enabled = true
                )
            ),
            '[]'::jsonb
        )
        WHERE jsonb_typeof(p.allowed_pools) = 'array'
        """
    )
    op.drop_table("agent_pool_config")
    op.drop_column("sub_pool_definition", "default_enabled")


def downgrade() -> None:
    op.create_table(
        "agent_pool_config",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("app_id", sa.UUID(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("health_status", sa.String(length=32), server_default=sa.text("'unknown'::character varying"), nullable=False),
        sa.Column("last_health_check_at", sa.DateTime(), nullable=True),
        sa.Column("metadata", JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_agent_pool_config_id"),
    )
    op.create_index("agent_pool_config_app_id_idx", "agent_pool_config", ["app_id"])
    op.create_index("agent_pool_config_enabled_idx", "agent_pool_config", ["enabled"])
    op.create_index("agent_pool_config_health_status_idx", "agent_pool_config", ["health_status"])

    op.add_column(
        "sub_pool_definition",
        sa.Column("default_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
