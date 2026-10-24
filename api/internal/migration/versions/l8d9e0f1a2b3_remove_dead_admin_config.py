"""remove dead admin config tables and fields

Revision ID: l8d9e0f1a2b3
Revises: k7b8c9d0e1f2
Create Date: 2026-10-24

清理 2026-10-24 审计确认的「有 UI / 有读取但运行时不消费」对象：
1. `cost_policy`：成本策略页 CRUD 的目标表，运行时 CostPolicyService 完全硬编码；
2. `tool_invocation_audit`：工具治理审计页签的数据源，全仓无写入，真实审计在 audit_log；
3. `tool_governance_policy` 的 visibility / max_invocations_per_request / cooldown_seconds：
   管理端可写，但 RuntimeToolGovernanceGate 与 SmartApprovalPolicyService 从不读取；
4. `workflow.is_public`：工作流广场下线后无人读取的「上架」标记（write-only）。
"""
from alembic import op
import sqlalchemy as sa

revision = "l8d9e0f1a2b3"
down_revision = "k7b8c9d0e1f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 工具治理：先删索引再删列
    op.drop_index("tool_governance_policy_visibility_idx", table_name="tool_governance_policy")
    op.drop_column("tool_governance_policy", "visibility")
    op.drop_column("tool_governance_policy", "max_invocations_per_request")
    op.drop_column("tool_governance_policy", "cooldown_seconds")

    # 工作流广场残留：is_public 无读取路径
    op.drop_index("workflow_is_public_idx", table_name="workflow")
    op.drop_column("workflow", "is_public")

    # 两张死表（均无外键依赖）
    op.drop_table("tool_invocation_audit")
    op.drop_table("cost_policy")


def downgrade() -> None:
    op.create_table(
        "cost_policy",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("policy_name", sa.String(length=255), nullable=False),
        sa.Column("model_tier", sa.String(length=64), server_default=sa.text("'2'::character varying"), nullable=False),
        sa.Column("max_cost_per_request", sa.Numeric(precision=12, scale=6), server_default=sa.text("0.000000"), nullable=False),
        sa.Column("billing_mode", sa.String(length=64), server_default=sa.text("'token'::character varying"), nullable=False),
        sa.Column("upgrade_threshold", sa.Numeric(precision=12, scale=6), server_default=sa.text("0.000000"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_cost_policy_id"),
    )
    op.create_index("cost_policy_name_idx", "cost_policy", ["policy_name"], unique=True)
    op.create_index("cost_policy_tier_idx", "cost_policy", ["model_tier"])

    op.create_table(
        "tool_invocation_audit",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("tool_id", sa.String(length=128), nullable=False),
        sa.Column("tool_name", sa.String(length=256), server_default=sa.text("''::character varying"), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=True),
        sa.Column("conversation_id", sa.UUID(), nullable=True),
        sa.Column("invocation_status", sa.String(length=32), server_default=sa.text("'success'::character varying"), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP(0)"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tool_invocation_audit_id"),
    )
    op.create_index("tool_invocation_audit_tool_id_idx", "tool_invocation_audit", ["tool_id"])
    op.create_index("tool_invocation_audit_status_idx", "tool_invocation_audit", ["invocation_status"])
    op.create_index("tool_invocation_audit_created_at_idx", "tool_invocation_audit", ["created_at"])

    op.add_column(
        "tool_governance_policy",
        sa.Column("visibility", sa.String(length=32), server_default=sa.text("'private'::character varying"), nullable=False),
    )
    op.add_column(
        "tool_governance_policy",
        sa.Column("max_invocations_per_request", sa.Integer(), server_default=sa.text("5"), nullable=False),
    )
    op.add_column(
        "tool_governance_policy",
        sa.Column("cooldown_seconds", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.create_index("tool_governance_policy_visibility_idx", "tool_governance_policy", ["visibility"])

    op.add_column(
        "workflow",
        sa.Column("is_public", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_index("workflow_is_public_idx", "workflow", ["is_public"])
