"""删除旧规则编排专属开关（Conductor 统一后不再使用）

Revision ID: a8f3c2d1b7e9
Revises: 064e1c854fa2
Create Date: 2026-10-29

背景：指挥官的决策层已统一为唯一引擎，OrchestratorService 只保留统一入口
（路由日志/工具子集/可观测）与简单安全回退。以下开关只在旧 TaskClassifier /
TaskPlanner / PoolIntentResolver / ExecutionModeSelector 链路中生效，统一后
不再有读取点，必须从数据库删除，避免后台出现“配了不生效”的开关：

- ENABLE_CONDUCTOR
- ENABLE_AGENT_METADATA_ROUTING
- ENABLE_COST_MODEL_ROUTING
- ENABLE_MODEL_ASSIGNMENT_POLICY
- ENABLE_RESULT_SYNTHESIZER

保留：ENABLE_ORCHESTRATOR / ENABLE_TOOL_POOL_RETRIEVAL /
ENABLE_MULTI_AGENT_EXECUTION / ENABLE_ROUTING_LOGS /
ENABLE_AUTO_DEEP_THINKING / 池治理三阶段 / ENABLE_DISTRIBUTION。
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "a8f3c2d1b7e9"
down_revision = "064e1c854fa2"
branch_labels = None
depends_on = None

_LEGACY_FLAGS = (
    ("ENABLE_CONDUCTOR", "Conductor decision layer", "Enable LLM conductor to replace rule-based orchestration for task planning and model matching", False, "medium", "orchestrator"),
    ("ENABLE_AGENT_METADATA_ROUTING", "Agent metadata routing", "Use agent metadata to select candidate agent pools", True, "medium", "skip_agent_subset"),
    ("ENABLE_COST_MODEL_ROUTING", "Cost model routing", "Use cost policy to select model tier and budget hints", True, "medium", "safe_cheap_policy"),
    ("ENABLE_MODEL_ASSIGNMENT_POLICY", "Model assignment policy", "Enable model tier assignment based on routing decision and context", True, "low", "default_tier"),
    ("ENABLE_RESULT_SYNTHESIZER", "Task plan detail", "Enable detailed task planning metadata; result synthesis execution is not wired", False, "medium", "empty_summary"),
)


def upgrade() -> None:
    codes = [item[0] for item in _LEGACY_FLAGS]
    op.execute(
        sa.text(
            "DELETE FROM orchestration_feature_flag WHERE code = ANY(CAST(:codes AS varchar[]))"
        ).bindparams(codes="{" + ",".join(codes) + "}")
    )


def downgrade() -> None:
    connection = op.get_bind()
    for code, name, description, enabled, risk_level, fallback_behavior in _LEGACY_FLAGS:
        connection.execute(
            sa.text(
                "INSERT INTO orchestration_feature_flag "
                "(code, name, description, enabled, risk_level, fallback_behavior) "
                "VALUES (:code, :name, :description, :enabled, :risk_level, :fallback_behavior) "
                "ON CONFLICT (code) DO NOTHING"
            ),
            {
                "code": code,
                "name": name,
                "description": description,
                "enabled": enabled,
                "risk_level": risk_level,
                "fallback_behavior": fallback_behavior,
            },
        )
