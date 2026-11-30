from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, PrimaryKeyConstraint, String, Text, UUID, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from internal.extension.database_extension import db
from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ScheduleTask(Base):
    __tablename__ = "schedule_task"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_schedule_task_id"),
        Index("ix_schedule_task_account", "account_id"),
        Index("ix_schedule_task_enabled", "enabled"),
        Index("ix_schedule_task_admin_agent", "admin_agent_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(UUID, ForeignKey("account.id"), nullable=False)
    owner_type = Column(String(16), nullable=False, server_default=text("'user'::character varying"))
    name = Column(String(128), nullable=False)
    prompt = Column(Text, nullable=False)
    # 绑定的应用（可空）：空=通用助手任务，非空=按应用执行
    app_id = Column(UUID, ForeignKey("app.id"), nullable=True)
    # 绑定的管理端 Agent（ADMIN-P4 T3，可空）：仅 owner_type='admin' 的任务可绑定，
    # task_type=admin_agent_execution 时按 input_params 的 {board, action, payload} 周期执行板块动作
    admin_agent_id = Column(
        UUID,
        ForeignKey(
            "admin_agent.id",
            name="fk_schedule_task_admin_agent_id_admin_agent",
            # CASCADE：Agent 注销后其定时任务无人执行，一并清除（2026-11-30）
            ondelete="CASCADE",
        ),
        nullable=True,
    )
    # 任务类型：app_execution=绑定应用执行 / assistant_chat=通用助手对话
    task_type = Column(String(32), nullable=False, server_default=text("'assistant_chat'::character varying"))
    # 绑定应用时的输入参数（如 query、参数集合）
    input_params = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    trigger_type = Column(String(16), nullable=False, server_default=text("'cron'::character varying"))
    cron_expression = Column(String(64), nullable=False)
    cron_humanized = Column(String(255), nullable=False, server_default=text("''::character varying"))
    interval_config = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # 单次任务（trigger_type=once）的执行时刻（UTC naive）；执行完成后任务自动入回收站
    run_at = Column(DateTime, nullable=True)
    enabled = Column(db.Boolean, nullable=False, server_default=text("true"))
    status = Column(String(32), nullable=False, server_default=text("'active'::character varying"))
    description = Column(String(512), nullable=False, server_default=text("''::character varying"))
    # 执行位置：NULL=云端（默认）；非空=指定桌面设备（与会话 desktop_device_id 同语义）
    desktop_device_id = Column(String(128), nullable=True)
    # 执行上下文模式（isolated/reuse_task/bound，语义见 ScheduleTaskService.CONTEXT_MODES）：
    # isolated=每次执行新建会话；reuse_task=复用 target_conversation_id 指向的会话，
    # 首次执行后写回；bound=汇报到指定的 target_conversation_id 会话。
    context_mode = Column(
        String(16), nullable=False, server_default=text("'isolated'::character varying")
    )
    # 目标会话（reuse_task 首次执行后写回 / bound 创建时指定）；会话被删除时 FK 置空，
    # 执行侧按「目标不可用」降级处理（reuse_task 新建并重新写回，bound 降级为独立会话）。
    target_conversation_id = Column(
        UUID,
        ForeignKey("conversation.id", ondelete="SET NULL"),
        nullable=True,
    )
    context = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    run_count = Column(Integer, nullable=False, server_default=text("0"))
    last_run_at = Column(DateTime, nullable=True)
    last_run_status = Column(String(32), nullable=True)
    last_result = Column(Text, nullable=True)
    next_run_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    updated_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), server_onupdate=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive)

    owner_account = relationship("Account", foreign_keys=[account_id], lazy="joined")


class ScheduleTaskRun(Base):
    __tablename__ = "schedule_task_run"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_schedule_task_run_id"),
        Index("ix_schedule_task_run_task", "schedule_task_id"),
        Index("ix_schedule_task_run_account", "account_id"),
        Index("ix_schedule_task_run_admin_agent", "admin_agent_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    schedule_task_id = Column(UUID, ForeignKey("schedule_task.id"), nullable=False)
    account_id = Column(UUID, ForeignKey("account.id"), nullable=False)
    owner_type = Column(String(16), nullable=False, server_default=text("'user'::character varying"))
    # 绑定的管理端 Agent（ADMIN-P4 T3，可空）：透传 schedule_task.admin_agent_id
    admin_agent_id = Column(
        UUID,
        ForeignKey(
            "admin_agent.id",
            name="fk_schedule_task_run_admin_agent_id_admin_agent",
            ondelete="CASCADE",
        ),
        nullable=True,
    )
    trigger_source = Column(String(32), nullable=False, server_default=text("'schedule'::character varying"))
    status = Column(String(32), nullable=False, server_default=text("'running'::character varying"))
    started_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    finished_at = Column(DateTime, nullable=True)
    result_summary = Column(Text, nullable=True)
    result_data = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    error_message = Column(Text, nullable=True)
    # 工作项生命周期投影（2026-11-03）
    work_item_id = Column(UUID, nullable=True)

    schedule_task = relationship("ScheduleTask", foreign_keys=[schedule_task_id], lazy="joined")
