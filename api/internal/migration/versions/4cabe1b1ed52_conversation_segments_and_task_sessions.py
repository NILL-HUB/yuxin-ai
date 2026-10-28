"""conversation segments, fact ledger and task sessions

Revision ID: 4cabe1b1ed52
Revises: ab788c224f78
Create Date: 2026-10-29

会话上下文治理 P2/P4 的结构性迁移：

- ``conversation_segment``：持久化上下文边界 + 章摘要 + 本段事实；
- ``conversation``：父子会话字段、事实台账、嵌套深度；
- ``task_session``：子任务持久投影（执行态权威仍在 SubtaskRegistry）；
- 一次性回填：现有 ``conversation.summary`` → 一条 seq=1 的段；
- 删除旧摘要三列（离线开发模式，运行时不留兼容分支）。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "4cabe1b1ed52"
down_revision = "ab788c224f78"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "conversation", sa.Column("parent_conversation_id", sa.UUID(), nullable=True)
    )
    op.add_column(
        "conversation", sa.Column("root_conversation_id", sa.UUID(), nullable=True)
    )
    op.add_column(
        "conversation",
        sa.Column(
            "session_kind",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'chat'"),
        ),
    )
    op.add_column(
        "conversation",
        sa.Column(
            "depth", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
    )
    op.add_column(
        "conversation",
        sa.Column(
            "fact_ledger",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_index(
        "conversation_parent_conversation_idx",
        "conversation",
        ["parent_conversation_id"],
    )
    op.create_index(
        "conversation_root_conversation_idx",
        "conversation",
        ["root_conversation_id"],
    )

    op.create_table(
        "conversation_segment",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("start_message_id", sa.UUID(), nullable=True),
        sa.Column("end_message_id", sa.UUID(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column(
            "facts",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("token_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("trigger", sa.String(length=32), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_conversation_segment_id"),
        sa.UniqueConstraint(
            "conversation_id", "seq", name="uq_conversation_segment_conversation_seq"
        ),
    )
    op.create_index(
        "conversation_segment_conversation_idx",
        "conversation_segment",
        ["conversation_id", "seq"],
    )

    op.create_table(
        "task_session",
        sa.Column("id", sa.UUID(), server_default=sa.text("uuid_generate_v4()"), nullable=False),
        sa.Column("root_conversation_id", sa.UUID(), nullable=False),
        sa.Column("parent_message_id", sa.UUID(), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=True),
        sa.Column("agent_name", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("summary", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column(
            "result_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("child_conversation_id", sa.UUID(), nullable=True),
        sa.Column("depth", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "cost",
            sa.Numeric(precision=12, scale=7),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(0)"),
        ),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_task_session_id"),
        sa.UniqueConstraint(
            "root_conversation_id",
            "parent_message_id",
            "task_id",
            name="uq_task_session_root_message_task",
        ),
    )
    op.create_index(
        "task_session_root_message_idx",
        "task_session",
        ["root_conversation_id", "parent_message_id"],
    )

    # 一次性回填：现有 summary → 一条段；end_message_id 取会话最新消息。
    op.execute(
        """
        INSERT INTO conversation_segment (
            conversation_id, seq, start_message_id, end_message_id,
            summary, facts, token_count, trigger
        )
        SELECT
            c.id,
            1,
            NULL,
            m.id,
            c.summary,
            '{}'::jsonb,
            0,
            'migration'
        FROM conversation AS c
        JOIN LATERAL (
            SELECT id FROM message
            WHERE message.conversation_id = c.id
            ORDER BY created_at DESC
            LIMIT 1
        ) AS m ON TRUE
        WHERE COALESCE(c.summary, '') <> ''
        """
    )

    op.drop_column("conversation", "distant_summaries")
    op.drop_column("conversation", "last_summarized_message_index")
    op.drop_column("conversation", "summary")


def downgrade() -> None:
    op.add_column(
        "conversation",
        sa.Column("summary", sa.Text(), nullable=False, server_default=sa.text("''::text")),
    )
    op.add_column(
        "conversation",
        sa.Column(
            "distant_summaries",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "conversation",
        sa.Column(
            "last_summarized_message_index",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.execute(
        """
        UPDATE conversation AS c
        SET summary = s.summary
        FROM (
            SELECT DISTINCT ON (conversation_id) conversation_id, summary
            FROM conversation_segment
            ORDER BY conversation_id, seq DESC
        ) AS s
        WHERE c.id = s.conversation_id
        """
    )
    op.drop_index("task_session_root_message_idx", table_name="task_session")
    op.drop_table("task_session")
    op.drop_index(
        "conversation_segment_conversation_idx", table_name="conversation_segment"
    )
    op.drop_table("conversation_segment")
    op.drop_index("conversation_root_conversation_idx", table_name="conversation")
    op.drop_index("conversation_parent_conversation_idx", table_name="conversation")
    op.drop_column("conversation", "fact_ledger")
    op.drop_column("conversation", "depth")
    op.drop_column("conversation", "session_kind")
    op.drop_column("conversation", "root_conversation_id")
    op.drop_column("conversation", "parent_conversation_id")
