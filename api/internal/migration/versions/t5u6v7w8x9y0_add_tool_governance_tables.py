"""工具治理地基：调用日聚合 / 外部目录 / 能力缺口 / 获取提案

Revision ID: t5u6v7w8x9y0
Revises: x7f8a9b0c1d2
Create Date: 2026-11-05

包含四件事：
1. 新建 `tool_usage_daily`：工具级调用日聚合，作为排序权重、淘汰判定、自动审批
   证据的唯一数据源（此前 ToolRanker 的 success_rate/health/latency 三项权重无写入点）。
2. 新建 `tool_source_catalog` / `tool_catalog_source_state`：外部目录项与同步游标。
   目录项只存元数据，安装是审批后的独立动作。
3. 新建 `capability_gap_event` / `tool_acquisition_proposal`：能力缺口证据与获取提案。
4. `tool_governance_policy.tool_id` 建唯一约束（先清理历史重复行，保留最新一条），
   否则 `_query_policy().one_or_none()` 遇重复会抛 MultipleResultsFound。
   同时给 `mcp_provider` 加 `consecutive_probe_failures`，供淘汰扫描判定实例失联。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "t5u6v7w8x9y0"
down_revision = "x7f8a9b0c1d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tool_usage_daily",
        sa.Column("id", postgresql.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("tool_id", sa.String(160), nullable=False),
        sa.Column("source_type", sa.String(64), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("tool_name", sa.String(256), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("runtime_name", sa.String(256), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("stat_date", sa.Date(), nullable=False),
        sa.Column("call_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("success_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("failure_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("blocked_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("avg_latency_ms", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_latency_ms", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("distinct_accounts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_called_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tool_usage_daily_id"),
        sa.UniqueConstraint("tool_id", "stat_date", name="uq_tool_usage_daily_tool_date"),
    )
    op.create_index("tool_usage_daily_stat_date_idx", "tool_usage_daily", ["stat_date"])
    op.create_index("tool_usage_daily_source_type_idx", "tool_usage_daily", ["source_type"])

    op.create_table(
        "tool_source_catalog",
        sa.Column("id", postgresql.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("external_id", sa.String(512), nullable=False),
        sa.Column("name", sa.String(256), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("title", sa.String(256), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("description", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("transport_kind", sa.String(32), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("transport_spec", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("repository_url", sa.String(512), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("version", sa.String(64), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("is_latest", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("publisher_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("publisher_name", sa.String(256), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("risk_hints", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("license_note", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("status", sa.String(32), server_default=sa.text("'discovered'::character varying"), nullable=False),
        sa.Column("installed_provider_id", sa.String(128), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tool_source_catalog_id"),
        sa.UniqueConstraint("source", "external_id", name="uq_tool_source_catalog_source_external"),
    )
    op.create_index("tool_source_catalog_status_idx", "tool_source_catalog", ["status"])
    op.create_index("tool_source_catalog_name_idx", "tool_source_catalog", ["name"])
    op.create_index("tool_source_catalog_fetched_idx", "tool_source_catalog", ["fetched_at"])

    op.create_table(
        "tool_catalog_source_state",
        sa.Column("id", postgresql.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("cursor", sa.String(512), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("item_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tool_catalog_source_state_id"),
        sa.UniqueConstraint("source", name="uq_tool_catalog_source_state_source"),
    )

    op.create_table(
        "capability_gap_event",
        sa.Column("id", postgresql.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("gap_key", sa.String(512), nullable=False),
        sa.Column("capability_descriptor", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("account_id", postgresql.UUID(), nullable=True),
        sa.Column("conversation_id", postgresql.UUID(), nullable=True),
        sa.Column("message_id", postgresql.UUID(), nullable=True),
        sa.Column("task_episode_id", postgresql.UUID(), nullable=True),
        sa.Column("tool_hint", sa.String(256), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("reason", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_capability_gap_event_id"),
    )
    op.create_index("capability_gap_event_gap_key_created_idx", "capability_gap_event", ["gap_key", "created_at"])
    op.create_index("capability_gap_event_account_created_idx", "capability_gap_event", ["account_id", "created_at"])

    op.create_table(
        "tool_acquisition_proposal",
        sa.Column("id", postgresql.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("status", sa.String(32), server_default=sa.text("'pending'::character varying"), nullable=False),
        sa.Column("gap_key", sa.String(512), nullable=False),
        sa.Column("gap_descriptor", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("candidates", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("recommended_action", sa.String(32), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("selected_candidate", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("approval_tier", sa.String(8), server_default=sa.text("'C'::character varying"), nullable=False),
        sa.Column("risk_level", sa.String(32), server_default=sa.text("'medium'::character varying"), nullable=False),
        sa.Column("decision_reason", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("gap_embedding", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("dedupe_similarity", sa.String(16), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("proposer_agent", sa.String(64), server_default=sa.text("'tool_acquisition'::character varying"), nullable=False),
        sa.Column("reviewer_agent", sa.String(64), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.Column("review_comment", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("installed_source_type", sa.String(32), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("installed_provider_id", sa.String(128), nullable=True),
        sa.Column("installed_tool_id", sa.String(160), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("applied_at", sa.DateTime(), nullable=True),
        sa.Column("observation_until", sa.DateTime(), nullable=True),
        sa.Column("observation_result", sa.String(32), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("rolled_back_at", sa.DateTime(), nullable=True),
        sa.Column("rollback_reason", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tool_acquisition_proposal_id"),
    )
    op.create_index("tool_acquisition_proposal_status_created_idx", "tool_acquisition_proposal", ["status", "created_at"])
    op.create_index("tool_acquisition_proposal_gap_key_idx", "tool_acquisition_proposal", ["gap_key"])
    op.create_index("tool_acquisition_proposal_tier_idx", "tool_acquisition_proposal", ["approval_tier"])

    # 清理 tool_governance_policy 的历史重复 tool_id（保留最新一条），再建唯一约束。
    # 不清理会直接建索引失败；保留最新符合「后写覆盖」语义。
    op.execute(
        """
        DELETE FROM tool_governance_policy p
        USING tool_governance_policy q
        WHERE p.tool_id = q.tool_id
          AND (p.created_at, p.id) < (q.created_at, q.id)
        """
    )
    op.create_index(
        "uq_tool_governance_policy_tool_id",
        "tool_governance_policy",
        ["tool_id"],
        unique=True,
    )

    op.add_column(
        "mcp_provider",
        sa.Column("consecutive_probe_failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("mcp_provider", "consecutive_probe_failures")
    op.drop_index("uq_tool_governance_policy_tool_id", table_name="tool_governance_policy")
    op.drop_table("tool_acquisition_proposal")
    op.drop_table("capability_gap_event")
    op.drop_table("tool_catalog_source_state")
    op.drop_table("tool_source_catalog")
    op.drop_table("tool_usage_daily")
