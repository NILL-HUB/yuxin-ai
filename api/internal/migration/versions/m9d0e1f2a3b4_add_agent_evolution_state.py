"""add agent_evolution_state (垂直 App 自进化状态)

Revision ID: m9d0e1f2a3b4
Revises: l8c9d0e1f2a3
Create Date: 2026-10-28

背景：指挥官（小钰）需要把用户反复执行的确定性任务沉淀为垂直 App，并持续
补齐工具/提示词/画像/模型/知识库。本表按任务签名记录对应的平台 App 与进化
节奏，保证「同一签名只建一个 App、样本积累够了才再进化」。
"""
from alembic import op
import sqlalchemy as sa

revision = "m9d0e1f2a3b4"
down_revision = "l8c9d0e1f2a3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_evolution_state",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("source_signature", sa.String(length=255), nullable=False),
        sa.Column("cluster_category", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("app_id", sa.UUID(), nullable=True),
        sa.Column("last_proposal_id", sa.UUID(), nullable=True),
        sa.Column("last_sample_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("evolution_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_evolved_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.PrimaryKeyConstraint("id", name="pk_agent_evolution_state_id"),
    )
    op.create_index(
        "agent_evolution_state_signature_uidx",
        "agent_evolution_state",
        ["source_signature"],
        unique=True,
    )
    op.create_index("agent_evolution_state_app_idx", "agent_evolution_state", ["app_id"])


def downgrade() -> None:
    op.drop_index("agent_evolution_state_app_idx", table_name="agent_evolution_state")
    op.drop_index("agent_evolution_state_signature_uidx", table_name="agent_evolution_state")
    op.drop_table("agent_evolution_state")
