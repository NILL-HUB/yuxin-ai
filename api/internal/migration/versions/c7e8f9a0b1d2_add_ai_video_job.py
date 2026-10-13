"""add ai_video_job

AI 视频生成（百炼/通义万相）改为**异步提交 + 轮询回调**：提交只做一次秒级调用并落一行
作业记录，真正的出片由 Celery beat 周期任务轮询百炼任务状态，成功后下载入库并回填对话消息。

为什么需要这张表（而不是只放 Redis）：
- **可恢复**：进程重启后未完成的作业仍能被轮询到，用户不会「等一个永远不来的结果」；
- **可观测**：状态/错误/产物 document_id 落库，客服与排查有据可依；
- **不再阻塞**：此前 `bl video generate`（同步轮询）会占住一个 Celery worker 最长 55 分钟
  （实测峰值排队约 25 分钟）——现在长等待完全消除，worker 只做秒级提交与秒级查状态。

Revision ID: c7e8f9a0b1d2
Revises: b91ffaac5f5a
Create Date: 2026-10-13
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "c7e8f9a0b1d2"
down_revision = "b91ffaac5f5a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_video_job",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False, server_default=sa.text("uuid_generate_v4()")),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default=sa.text("'bailian'::character varying")),
        sa.Column("task_id", sa.String(length=128), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("model", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("prompt", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("name", sa.String(length=255), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'submitted'::character varying")),
        sa.Column("error", sa.Text(), nullable=False, server_default=sa.text("''::text")),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("message_id", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("conversation_id", sa.String(length=64), nullable=False, server_default=sa.text("''::character varying")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP(0)")),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_ai_video_job_id"),
    )
    op.create_index("ai_video_job_account_id_idx", "ai_video_job", ["account_id"])
    op.create_index("ai_video_job_status_idx", "ai_video_job", ["status"])
    op.create_index("ai_video_job_task_id_idx", "ai_video_job", ["task_id"])
    # 同一百炼任务只允许一条作业记录（防重复提交/重复回填）
    op.create_index(
        "ai_video_job_provider_task_uniq",
        "ai_video_job",
        ["provider", "task_id"],
        unique=True,
        postgresql_where=sa.text("task_id <> ''::character varying"),
    )


def downgrade() -> None:
    op.drop_index("ai_video_job_provider_task_uniq", table_name="ai_video_job")
    op.drop_index("ai_video_job_task_id_idx", table_name="ai_video_job")
    op.drop_index("ai_video_job_status_idx", table_name="ai_video_job")
    op.drop_index("ai_video_job_account_id_idx", table_name="ai_video_job")
    op.drop_table("ai_video_job")
