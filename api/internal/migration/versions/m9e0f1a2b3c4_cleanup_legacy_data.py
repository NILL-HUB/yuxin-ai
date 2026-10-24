"""cleanup legacy metadata, duplicate builtin tools and empty legacy tables

Revision ID: m9e0f1a2b3c4
Revises: l8d9e0f1a2b3
Create Date: 2026-10-24

数据级清理（与 2026-10-24 死接线审计配套）：
1. 4 个应用的 agent_metadata 仍是旧键 `pool` / `tier`，运行时只认
   `primary_pool` / `model_tier`，旧键会被 normalize 静默丢弃 →
   迁移为规范键，并从 agent_pool_config.metadata 回填 capabilities/task_types；
2. `browser_action` / `computer_action` 各有两条 catalog 重复行，同步服务只更新第一条
   → 按 (provider_id, name) 去重并加唯一约束，防止再次产生；
3. 7 张早期知识库 schema 空表（无 ORM 模型、无原生 SQL 引用）→ drop；
4. agent_pool_config.metadata 中运行时不读的副本键 → 删除，路由字段只保留 App.agent_metadata。

注意：第 3 项为不可逆数据清理；迁移前已实测这些表均为 0 行。downgrade 仅恢复
agent_metadata 旧键与唯一约束，不重建历史空表（重建空表没有业务价值）。
"""
from alembic import op
import sqlalchemy as sa

revision = "m9e0f1a2b3c4"
down_revision = "l8d9e0f1a2b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) agent_metadata 旧键归一 + 从池配置回填能力/任务类型
    op.execute(
        sa.text(
            """
            UPDATE app AS a
            SET agent_metadata =
                (a.agent_metadata - 'pool' - 'tier')
                || jsonb_build_object(
                    'primary_pool',
                    COALESCE(NULLIF(a.agent_metadata->>'primary_pool', ''), a.agent_metadata->>'pool', 'general'),
                    'model_tier',
                    COALESCE(NULLIF(a.agent_metadata->>'model_tier', ''), a.agent_metadata->>'tier', 'standard')
                )
                || jsonb_strip_nulls(
                    jsonb_build_object(
                        'capabilities',
                        CASE WHEN a.agent_metadata ? 'capabilities'
                             THEN a.agent_metadata->'capabilities'
                             ELSE c.metadata->'capabilities' END,
                        'task_types',
                        CASE WHEN a.agent_metadata ? 'task_types'
                             THEN a.agent_metadata->'task_types'
                             ELSE c.metadata->'task_types' END,
                        'cost_level',
                        CASE WHEN a.agent_metadata ? 'cost_level'
                             THEN a.agent_metadata->'cost_level'
                             ELSE c.metadata->'cost_level' END
                    )
                )
            FROM agent_pool_config AS c
            WHERE c.app_id = a.id
            """
        )
    )

    # 2) 池配置只保留部署/展示元数据，路由字段不再保留副本
    op.execute(
        sa.text(
            """
            UPDATE agent_pool_config
            SET metadata = metadata
                - 'capabilities'
                - 'task_types'
                - 'cost_level'
                - 'max_concurrent'
                - 'require_code_review'
                - 'workflow_bound'
                - 'retrieval_strategy'
            WHERE metadata ?| ARRAY[
                'capabilities', 'task_types', 'cost_level', 'max_concurrent',
                'require_code_review', 'workflow_bound', 'retrieval_strategy'
            ]
            """
        )
    )

    # 3) 内置工具去重（同一 provider + name 只保留一条），然后加唯一约束
    op.execute(
        sa.text(
            """
            DELETE FROM builtin_tool AS duplicate
            USING builtin_tool AS keeper
            WHERE duplicate.provider_id = keeper.provider_id
              AND duplicate.name = keeper.name
              AND duplicate.ctid > keeper.ctid
            """
        )
    )
    op.create_unique_constraint(
        "uq_builtin_tool_provider_tool_name",
        "builtin_tool",
        ["provider_id", "name"],
    )

    # 4) 7 张早期知识库 schema 空表（已实测 0 行、无 ORM 模型、无原生 SQL 引用）
    op.execute("DROP TABLE IF EXISTS app_dataset_join")
    op.execute("DROP TABLE IF EXISTS dataset_query")
    op.execute("DROP TABLE IF EXISTS keyword_table")
    op.execute("DROP TABLE IF EXISTS segment")
    op.execute("DROP TABLE IF EXISTS process_rule")
    op.execute("DROP TABLE IF EXISTS document")
    op.execute("DROP TABLE IF EXISTS dataset")


def downgrade() -> None:
    op.drop_constraint("uq_builtin_tool_provider_tool_name", "builtin_tool", type_="unique")

    # 反向归一：primary_pool/model_tier → pool/tier（capabilities/task_types 保留，
    # 因为无法判断它们原本是否来自池配置；数据清理以正向为准）
    op.execute(
        sa.text(
            """
            UPDATE app
            SET agent_metadata =
                (agent_metadata - 'primary_pool' - 'model_tier')
                || jsonb_build_object(
                    'pool', COALESCE(agent_metadata->>'primary_pool', 'general'),
                    'tier', COALESCE(agent_metadata->>'model_tier', 'standard')
                )
            WHERE agent_metadata ? 'primary_pool' OR agent_metadata ? 'model_tier'
            """
        )
    )
