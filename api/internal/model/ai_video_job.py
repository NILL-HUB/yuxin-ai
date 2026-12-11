"""AI 视频生成作业（异步提交 + 轮询回调）。

背景（2026-10-13）：此前 `bl video generate`（同步轮询）会占住一个 Celery worker
最长 55 分钟（实测峰值排队约 25 分钟）——第三方调用的长等待把 worker 线程绑死。
现改为**两段式**：

1. **提交**（秒级）：`bl video generate --async` 只拿到 task_id，落一行本表记录即返回；
2. **回调**（秒级 × N）：Celery beat 周期任务轮询 `bl video task get`，成功后
   `bl video download` 取件 → 入成品库 → 回填对话消息。

状态机：`submitted` →（百炼侧 PENDING/RUNNING）→ `running` → `succeeded`
（失败 `failed`；超过保留期仍未完成 `expired`，由轮询任务判定并通知用户）。
"""
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UUID,
    text,
)

from internal.extension.database_extension import db
from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AiVideoJob(Base):
    __tablename__ = "ai_video_job"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_ai_video_job_id"),
        Index("ai_video_job_account_id_idx", "account_id"),
        Index("ai_video_job_status_idx", "status"),
        Index("ai_video_job_task_id_idx", "task_id"),
    )

    # 作业状态（字符串常量，见下方 STATUS_* —— 单一权威，勿在别处硬编码）
    STATUS_SUBMITTED = "submitted"
    STATUS_RUNNING = "running"
    STATUS_SUCCEEDED = "succeeded"
    STATUS_FAILED = "failed"
    STATUS_EXPIRED = "expired"

    # 终态集合：轮询任务只推进非终态作业
    TERMINAL_STATUSES = (STATUS_SUCCEEDED, STATUS_FAILED, STATUS_EXPIRED)

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(UUID, nullable=False)
    provider = Column(String(32), nullable=False, server_default=text("'bailian'::character varying"))
    # 第三方任务 id（百炼 task_id）；唯一索引建在迁移里（部分唯一：非空才约束）
    task_id = Column(String(128), nullable=False, server_default=text("''::character varying"))
    model = Column(String(64), nullable=False, server_default=text("''::character varying"))
    prompt = Column(Text, nullable=False, server_default=text("''::text"))
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    status = Column(
        String(32), nullable=False, server_default=text("'submitted'::character varying")
    )
    error = Column(Text, nullable=False, server_default=text("''::text"))
    # 下载阶段重试计数：百炼侧已出片后下载失败（网络抖动等）按次数收敛，达上限即判失败
    attempts = Column(Integer, nullable=False, server_default=text("0"))
    # 成功后落库的成品文档（回填与排查用）
    document_id = Column(UUID, nullable=True)
    # 回填目标（对话内成片预览）
    message_id = Column(String(64), nullable=False, server_default=text("''::character varying"))
    conversation_id = Column(String(64), nullable=False, server_default=text("''::character varying"))
    # 出片实际时长（秒）：按秒计费的档位判据；0=未知时回退请求 duration
    duration_seconds = Column(Integer, nullable=False, server_default=text("0"))
    # 是否已按用量落账：轮询重试/多 worker 下保证只扣一次
    billing_charged = Column(Boolean, nullable=False, server_default=text("false"))
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    finished_at = Column(DateTime, nullable=True)

    @property
    def is_terminal(self) -> bool:
        return str(self.status or "") in self.TERMINAL_STATUSES
