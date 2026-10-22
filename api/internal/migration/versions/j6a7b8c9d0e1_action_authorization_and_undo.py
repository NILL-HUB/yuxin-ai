"""add action authorization, review audit and undo slot (B-7)

Revision ID: j6a7b8c9d0e1
Revises: i5f6a7b8c9d0
Create Date: 2026-10-22

背景：用户不应看到工具清单，只需授权「后果」。本迁移：
1. account_setting 增加五个后果授权开关（读/本机写/对外发送/花钱/删除）；
2. agent_action_review 记录每次审查判定（规则 + 模型）用于审计；
3. agent_undo_entry 提供单槽撤销（下一步操作即覆盖上一条）。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "j6a7b8c9d0e1"
down_revision = "i5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) 用户级后果授权（默认：读/本机写开，对外发送/花钱/删除关=每次确认）
    for name, default in (
        ("grant_read", "true"),
        ("grant_local_write", "true"),
        ("grant_external_send", "false"),
        ("grant_spend_money", "false"),
        ("grant_delete", "false"),
    ):
        op.add_column(
            "account_setting",
            sa.Column(
                name,
                sa.Boolean(),
                nullable=False,
                server_default=sa.text(default),
            ),
        )

    # 2) 审查审计
    op.create_table(
        "agent_action_review",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=True),
        sa.Column("tool_name", sa.String(length=128), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("consequence", sa.String(length=32), nullable=False, server_default=sa.text("'unknown'::character varying")),
        sa.Column("outcome", sa.String(length=32), nullable=False, server_default=sa.text("'require_confirm'::character varying")),
        sa.Column("rule_reason", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("rule_hits", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("model_verdict", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_agent_action_review_account_id_account",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_action_review_id"),
    )
    op.create_index(
        "agent_action_review_account_created_idx",
        "agent_action_review",
        ["account_id", "created_at"],
    )

    # 3) 单槽撤销
    op.create_table(
        "agent_undo_entry",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=True),
        sa.Column("action_type", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("target_type", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("target_id", sa.String(length=128), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("summary", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("before_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("compensation", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("reversible", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("status", sa.String(length=24), nullable=False, server_default=sa.text("'active'::character varying")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("superseded_at", sa.DateTime(), nullable=True),
        sa.Column("undone_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_agent_undo_entry_account_id_account",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_undo_entry_id"),
    )
    op.create_index(
        "agent_undo_entry_owner_status_idx",
        "agent_undo_entry",
        ["account_id", "conversation_id", "status"],
    )
    op.create_index(
        "agent_undo_entry_account_created_idx",
        "agent_undo_entry",
        ["account_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("agent_undo_entry_account_created_idx", table_name="agent_undo_entry")
    op.drop_index("agent_undo_entry_owner_status_idx", table_name="agent_undo_entry")
    op.drop_table("agent_undo_entry")

    op.drop_index("agent_action_review_account_created_idx", table_name="agent_action_review")
    op.drop_table("agent_action_review")

    for name in (
        "grant_delete",
        "grant_spend_money",
        "grant_external_send",
        "grant_local_write",
        "grant_read",
    ):
        op.drop_column("account_setting", name)
