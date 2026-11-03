"""work item foundation

Revision ID: w1a2b3c4d5e6
Revises: f7e8d9c0b1a2
Create Date: 2026-11-03

新增工作项生命周期投影与授权快照，并把四类现有执行记录挂到工作项：
- work_item：queued/running/idle/waiting_person/review/blocked/failed/done/cancelled
- work_mandate：不可变授权快照
- work_item_event：状态变更日志
- schedule_task_run / task_session / tool_confirmation / proactive_feed 增加 work_item_id

一次性回填只覆盖未结束记录；历史完成记录不迁移，运行时不写兼容分支。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "w1a2b3c4d5e6"
down_revision = "f7e8d9c0b1a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "work_item",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("owner_account_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("ref_id", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("parent_work_item_id", sa.UUID(), nullable=True),
        sa.Column("conversation_id", sa.UUID(), nullable=True),
        sa.Column("message_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("summary", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("state", sa.String(length=32), nullable=False, server_default=sa.text("'queued'::character varying")),
        sa.Column("state_reason", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("mandate_id", sa.UUID(), nullable=True),
        sa.Column("assignment", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("last_report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("resume", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("priority", sa.String(length=16), nullable=False, server_default=sa.text("'normal'::character varying")),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(["owner_account_id"], ["account.id"], name="fk_work_item_owner_account_id_account"),
        sa.PrimaryKeyConstraint("id", name="pk_work_item_id"),
        sa.UniqueConstraint("kind", "ref_id", name="uq_work_item_kind_ref"),
    )
    op.create_index("work_item_owner_state_updated_idx", "work_item", ["owner_account_id", "state", "updated_at"])
    op.create_index(
        "work_item_owner_state_priority_idx",
        "work_item",
        ["owner_account_id", "state", "priority", "updated_at"],
    )

    op.create_table(
        "work_mandate",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("work_item_id", sa.UUID(), nullable=False),
        sa.Column("owner_account_id", sa.UUID(), nullable=False),
        sa.Column("strength", sa.String(length=16), nullable=False, server_default=sa.text("'explicit'::character varying")),
        sa.Column("scope", sa.String(length=32), nullable=False, server_default=sa.text("'task'::character varying")),
        sa.Column("policy_version", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("matched_rules", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("consequence", sa.String(length=32), nullable=False, server_default=sa.text("'unknown'::character varying")),
        sa.Column("tool_name", sa.String(length=128), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoke_reason", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(["work_item_id"], ["work_item.id"], name="fk_work_mandate_work_item_id_work_item"),
        sa.ForeignKeyConstraint(["owner_account_id"], ["account.id"], name="fk_work_mandate_owner_account_id_account"),
        sa.PrimaryKeyConstraint("id", name="pk_work_mandate_id"),
        sa.UniqueConstraint("work_item_id", name="uq_work_mandate_work_item"),
    )
    op.create_index("work_mandate_owner_created_idx", "work_mandate", ["owner_account_id", "created_at"])

    op.create_table(
        "work_item_event",
        sa.Column("id", sa.UUID(), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("work_item_id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("from_state", sa.String(length=32), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("to_state", sa.String(length=32), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("reason", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("actor_type", sa.String(length=16), nullable=False, server_default=sa.text("'system'::character varying")),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.ForeignKeyConstraint(["work_item_id"], ["work_item.id"], name="fk_work_item_event_work_item_id_work_item"),
        sa.PrimaryKeyConstraint("id", name="pk_work_item_event_id"),
    )
    op.create_index("work_item_event_work_item_created_idx", "work_item_event", ["work_item_id", "created_at"])

    for table in ("schedule_task_run", "task_session", "tool_confirmation"):
        op.add_column(table, sa.Column("work_item_id", sa.UUID(), nullable=True))
        op.create_index(f"{table}_work_item_idx", table, ["work_item_id"])

    # 一次性回填未结束记录（历史完成记录不迁移）。
    op.execute(
        """
        INSERT INTO work_item (owner_account_id, kind, ref_id, title, state, state_reason, created_at, updated_at)
        SELECT owner_account_id, 'tool_confirmation', id::text, '待你确认的操作', 'waiting_person',
               '迁移回填：待审批', created_at, updated_at
        FROM tool_confirmation
        WHERE status = 'pending'
        """
    )
    op.execute(
        """
        INSERT INTO work_item (owner_account_id, kind, ref_id, title, state, state_reason, created_at, updated_at)
        SELECT account_id, 'schedule_run', id::text, '定时任务运行', 'running',
               '迁移回填：运行中', started_at, started_at
        FROM schedule_task_run
        WHERE status = 'running'
        """
    )
    op.execute(
        """
        INSERT INTO work_item (owner_account_id, kind, ref_id, title, state, state_reason, created_at, updated_at)
        SELECT c.created_by, 'task_session', ts.id::text,
               COALESCE(NULLIF(ts.agent_name, ''), '子任务'),
               CASE WHEN ts.status = 'running' THEN 'running' ELSE 'queued' END,
               '迁移回填：任务会话', ts.created_at, ts.created_at
        FROM task_session ts
        JOIN conversation c ON c.id = ts.root_conversation_id
        WHERE ts.status IN ('pending', 'running')
        """
    )

    op.execute(
        """
        UPDATE tool_confirmation tc
        SET work_item_id = wi.id
        FROM work_item wi
        WHERE wi.kind = 'tool_confirmation' AND wi.ref_id = tc.id::text
        """
    )
    op.execute(
        """
        UPDATE schedule_task_run sr
        SET work_item_id = wi.id
        FROM work_item wi
        WHERE wi.kind = 'schedule_run' AND wi.ref_id = sr.id::text
        """
    )
    op.execute(
        """
        UPDATE task_session ts
        SET work_item_id = wi.id
        FROM work_item wi
        WHERE wi.kind = 'task_session' AND wi.ref_id = ts.id::text
        """
    )


def downgrade() -> None:
    for table in ("tool_confirmation", "task_session", "schedule_task_run"):
        op.drop_index(f"{table}_work_item_idx", table_name=table)
        op.drop_column(table, "work_item_id")
    op.drop_index("work_item_event_work_item_created_idx", table_name="work_item_event")
    op.drop_table("work_item_event")
    op.drop_index("work_mandate_owner_created_idx", table_name="work_mandate")
    op.drop_table("work_mandate")
    op.drop_index("work_item_owner_state_priority_idx", table_name="work_item")
    op.drop_index("work_item_owner_state_updated_idx", table_name="work_item")
    op.drop_table("work_item")
