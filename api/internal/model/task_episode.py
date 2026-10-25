"""任务片段事实表：一次用户请求 → 最终交付的可观测单元。

用于回答「同类任务能否一次解决、卡在哪、为什么失败、失败原因是什么」。
一行对应一条 `message`，写入点在助手链路的消息收口
（`AssistantAgentService._persist_assistant_thoughts`）。

约定：
- `outcome` 只写有证据的结论。正常结束写 `pending`，由后续信号（用户纠正、
  重复提问、回访）回填 `resolved` / `unresolved`——不虚报成功。
- `attribution` 是失败归因的固定枚举；P0 由规则判定，未知留空交离线阶段补。
- `task_signature` 为归一化后的 query（P0 文本，后续升级向量），用于同簇任务
  的首次成功率 / 轮数 / 放弃率统计。
"""
from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UUID,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class TaskEpisode(Base):
    __tablename__ = "task_episode"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_task_episode_id"),
        Index("task_episode_message_id_uniq", "message_id", unique=True),
        Index("task_episode_account_created_idx", "account_id", "created_at"),
        Index("task_episode_outcome_created_idx", "outcome", "created_at"),
        Index("task_episode_category_created_idx", "task_category", "created_at"),
        Index("task_episode_signature_idx", "task_signature"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))

    # 归属与执行主体
    account_id = Column(UUID, nullable=False)
    conversation_id = Column(UUID, nullable=False)
    message_id = Column(UUID, nullable=False)
    app_id = Column(UUID, nullable=True)
    app_config_id = Column(UUID, nullable=True)  # 版本锚点：改好了还是改坏了要能归因
    invoke_from = Column(String(64), nullable=False, server_default=text("''::character varying"))

    # 任务标识
    task_category = Column(String(64), nullable=False, server_default=text("''::character varying"))
    task_signature = Column(String(255), nullable=False, server_default=text("''::character varying"))

    # 结果判定
    outcome = Column(String(32), nullable=False, server_default=text("'pending'::character varying"))
    end_reason = Column(String(64), nullable=False, server_default=text("''::character varying"))
    attribution = Column(String(32), nullable=False, server_default=text("''::character varying"))

    # 过程统计
    tool_calls = Column(Integer, nullable=False, server_default=text("0"))
    tool_failures = Column(Integer, nullable=False, server_default=text("0"))
    tool_blocked = Column(Integer, nullable=False, server_default=text("0"))
    subtask_total = Column(Integer, nullable=False, server_default=text("0"))
    subtask_failed = Column(Integer, nullable=False, server_default=text("0"))

    # 成本
    latency_ms = Column(Integer, nullable=False, server_default=text("0"))
    total_token_count = Column(Integer, nullable=False, server_default=text("0"))
    total_price = Column(Numeric(10, 7), nullable=False, server_default=text("0.0"))

    # 用户反应（纠正/重问/停止等，由后续信号回填）
    user_reaction = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # 参与执行的子 Agent（平台 App UUID 列表）；免审批进化的质量门禁按此统计
    agent_ids = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # 原始问题（仅用于离线归因与人工抽查；对外接口不返回）
    query_excerpt = Column(Text, nullable=False, server_default=text("''::text"))

    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
