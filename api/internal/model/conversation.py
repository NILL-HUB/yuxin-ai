from sqlalchemy import (
    Column,
    UUID,
    String,
    Text,
    Integer,
    DateTime,
    Boolean,
    Numeric,
    Float,
    text,
    PrimaryKeyConstraint, func,
    Index,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship
from datetime import UTC, datetime

from internal.extension.database_extension import db
from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    """返回无时区的 UTC 时间，兼容数据库 DateTime 列且避免 utcnow 退化警告。"""
    return datetime.now(UTC).replace(tzinfo=None)


class Conversation(Base):
    """交流会话模型"""
    __tablename__ = "conversation"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_conversation_id"),
        Index("conversation_app_id_idx", "app_id"),
        Index("conversation_created_by_idx", "created_by"),
        # 定时任务聚合查询（按账号 + 来源 + 任务分组）走本索引
        Index(
            "conversation_schedule_task_idx",
            "created_by",
            "invoke_from",
            "schedule_task_id",
        ),
        Index("conversation_parent_conversation_idx", "parent_conversation_id"),
        Index("conversation_root_conversation_idx", "root_conversation_id"),
        Index(
            "conversation_previous_conversation_idx", "previous_conversation_id"
        ),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    app_id = Column(UUID, nullable=False)  # 关联应用id
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))  # 会话名称
    # 消息计数缓存：长会话每轮 COUNT(*) 会随消息数线性变慢，改用计数器；
    # 未接入自增的入口在读取时回退 COUNT 并回填（仅缓存，不是数据源）。
    message_seq = Column(Integer, nullable=False, server_default=text("0"))
    # 自动轮换：新会话指回被轮换的上一条会话（便于「上次聊到哪」追溯）。
    previous_conversation_id = Column(UUID, nullable=True)
    # 轮换交接摘要：上一条会话最新段摘要（有界），避免轮换后短期失忆。
    handoff_summary = Column(
        Text, nullable=False, server_default=text("''::text")
    )
    # 嵌套任务会话（默认单会话）：root 为 NULL；子会话指回父/根，深度上限 2。
    parent_conversation_id = Column(UUID, nullable=True)
    root_conversation_id = Column(UUID, nullable=True)
    session_kind = Column(
        String(32), nullable=False, server_default=text("'chat'")
    )  # chat / sub_agent / background
    depth = Column(Integer, nullable=False, server_default=text("0"))
    # 会话级事实台账：用户明确说过的姓名、偏好、约束、ID、路径、决策；
    # 每轮完整注入，不参与摘要压缩（硬上限由 SegmentService 控制）。
    fact_ledger = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_pinned = Column(Boolean, nullable=False, server_default=text("false"))  # 是否置顶
    is_deleted = Column(Boolean, nullable=False, server_default=text("false"))  # 是否删除
    invoke_from = Column(String(255), nullable=False, server_default=text("''::character varying"))  # 调用来源
    # 定时任务会话的任务归属（invoke_from='schedule' 时写入；其他来源为 NULL）。
    # 用途：会话列表按任务聚合、点进某次执行看上下文。历史孤儿会话为 NULL。
    schedule_task_id = Column(UUID, nullable=True)
    # 任务触发类型的**快照**（once / cron / interval）。为什么要冗余存：
    # once 任务执行后**任务与运行记录会被物理删除**（回收站 7 天），届时 JOIN
    # 不到任务、无法再判断"这条会话来自单次任务"，而"单次任务不进会话列表"
    # 恰恰依赖该判断。快照让会话自包含，不依赖任务仍然存在。
    schedule_trigger_type = Column(String(32), nullable=True)
    # 会话绑定的桌面设备（desktop_device.device_id；NULL=按「默认设备 > 最近在线」自动解析）。
    # 手机/Web 显式选择设备后写入；显式清空（空串）表示解绑回自动解析。
    desktop_device_id = Column(String(128), nullable=True)
    created_by = Column(
        UUID,
        nullable=True,
    )  # 会话创建者，会随着invoke_from的差异记录不同的信息，其中web_app和debugger会记录账号id、service_api会记录终端用户id
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text('CURRENT_TIMESTAMP(0)'),
        server_onupdate=text('CURRENT_TIMESTAMP(0)'),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP(0)'))

    @property
    def is_new(self) -> bool:
        """只读属性，用于判断该会话是否第一次创建。

        优先读 ``message_seq`` 计数器（O(1)）；为 0 表示历史会话未回填，
        回退 COUNT 保持旧行为，避免把有历史消息的会话误判为「新」。
        """
        cached = int(self.message_seq or 0)
        if cached > 1:
            return False
        if cached == 1:
            return True
        message_count = db.session.query(func.count(Message.id)).filter(
            Message.conversation_id == self.id,
            Message.is_deleted == False,
        ).scalar()

        return False if message_count > 1 else True


class Message(Base):
    """交流消息模型"""
    __tablename__ = "message"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_message_id"),
        Index("message_app_id_idx", "app_id"),
        Index("message_conversation_id_idx", "conversation_id"),
        Index("message_created_by_idx", "created_by"),
        # 最近会话列表按「账号 + 时间」排序/去重；缺此索引时随消息总量线性变慢。
        Index(
            "message_created_by_created_at_idx",
            "created_by",
            text("created_at DESC"),
        ),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))

    # 消息关联的记录
    app_id = Column(UUID, nullable=False)  # 关联应用id
    conversation_id = Column(UUID, nullable=False)  # 关联会话id
    invoke_from = Column(
        String(255),
        nullable=False,
        server_default=text("''::character varying"),
    )  # 调用来源，涵盖service_api、web_app、debugger等
    created_by = Column(UUID, nullable=False)  # 消息的创建来源，有可能是 钰见我 的用户，也有可能是开放 API 的终端用户

    # 消息关联的原始问题
    query = Column(Text, nullable=False, server_default=text("''::text"))  # 用户提问的原始query
    image_urls = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))  # 用户提问的图片URL列表信息
    message = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))  # 产生answer的消息列表
    message_token_count = Column(Integer, nullable=False, server_default=text("0"))  # 消息列表的token总数
    message_unit_price = Column(Numeric(10, 7), nullable=False, server_default=text("0.0"))  # 消息的单价
    message_price_unit = Column(Numeric(10, 4), nullable=False, server_default=text("0.0"))  # 消息的价格单位

    # 消息关联的答案信息
    answer = Column(Text, nullable=False, server_default=text("''::text"))  # Agent生成的消息答案
    answer_token_count = Column(Integer, nullable=False, server_default=text("0"))  # 消息答案的token数
    answer_unit_price = Column(Numeric(10, 7), nullable=False, server_default=text("0.0"))  # token的单位价格
    answer_price_unit = Column(Numeric(10, 4), nullable=False, server_default=text("0.0"))  # token的价格单位

    # 消息的相关统计信息
    latency = Column(Float, nullable=False, server_default=text("0.0"))  # 消息的总耗时
    is_deleted = Column(Boolean, nullable=False, server_default=text("false"))  # 软删除标记
    status = Column(String(255), nullable=False, server_default=text("''::character varying"))  # 消息的状态，涵盖正常、错误、停止
    # 任务终态（与 status 的「流式状态」语义分离）：pending/resolved/unresolved/failed/abandoned。
    # 正常结束只写 pending，由纠正/重问/回访等后续信号回填，不虚报成功。
    outcome = Column(String(32), nullable=False, server_default=text("'pending'::character varying"))
    end_reason = Column(String(64), nullable=False, server_default=text("''::character varying"))
    error = Column(Text, nullable=False, server_default=text("''::text"))  # 发生错误时记录的信息
    total_token_count = Column(Integer, nullable=False, server_default=text("0"))  # 消耗的总token数，计算步骤的消耗
    total_price = Column(Numeric(10, 7), nullable=False, server_default=text("0.0"))  # 消耗的总价格，计算步骤的总消耗
    # 本轮上下文账本（各层 token / 折叠 / 压缩动作），可空；用于长会话问题定位。
    context_ledger = Column(JSONB, nullable=True)
    suggested_questions = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))  # AI生成的建议问题列表

    # 消息时间相关信息
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text('CURRENT_TIMESTAMP(0)'),
        server_onupdate=text('CURRENT_TIMESTAMP(0)'),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP(0)'))

    # 智能体推理列表 创建表关联
    agent_thoughts = relationship(
        "MessageAgentThought",
        backref="msg",
        lazy="raise",
        passive_deletes="all",
        uselist=True,
        foreign_keys=[id],
        primaryjoin="MessageAgentThought.message_id == Message.id",
    )

    @property
    def conversation(self) -> Conversation:
        """只读属性，返回该消息对应的会话记录"""
        return db.session.query(Conversation).get(self.conversation_id)


class MessageAgentThought(Base):
    """智能体消息推理模型，用于记录Agent生成最终消息答案时"""
    __tablename__ = "message_agent_thought"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_message_agent_thought_id"),
        Index("message_agent_thought_app_id_idx", "app_id"),
        Index("message_agent_thought_conversation_id_idx", "conversation_id"),
        Index("message_agent_thought_message_id_idx", "message_id"),
        Index("message_agent_thought_created_by_idx", "created_by"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))

    # 推理步骤关联信息
    app_id = Column(UUID, nullable=False)  # 关联的应用id
    conversation_id = Column(UUID, nullable=False)  # 关联的会话id
    message_id = Column(UUID, nullable=False)  # 关联的消息id
    invoke_from = Column(
        String(255),
        nullable=False,
        server_default=text("''::character varying"),
    )  # 调用来源，涵盖service_api、web_app、debugger等
    created_by = Column(UUID, nullable=False)  # 消息的创建来源，有可能是 钰见我 的用户，也有可能是开放 API 的终端用户

    # 该步骤在消息中执行的位置
    position = Column(Integer, nullable=False, server_default=text("0"))  # 推理观察的位置

    # 推理与观察，分别记录LLM和非LLM产生的消息
    event = Column(String(255), nullable=False, server_default=text("''::character varying"))  # 事件名称
    thought = Column(Text, nullable=False, server_default=text("''::text"))  # 推理内容(存储LLM生成的内容)
    observation = Column(Text, nullable=False, server_default=text("''::text"))  # 观察内容(存储知识库、工具等非LLM生成的内容，用于让LLM观察)

    # 工具相关，涵盖工具名称、输入，在调用工具时会生成
    tool = Column(Text, nullable=False, server_default=text("''::text"))  # 调用工具名称
    tool_input = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))  # LLM调用工具的输入，如果没有则为空字典

    # Agent推理观察步骤使用的消息列表(传递prompt消息内容)
    message = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))  # 该步骤调用LLM使用的提示消息
    message_token_count = Column(Integer, nullable=False, server_default=text("0"))  # 消息花费的token数
    message_unit_price = Column(Numeric(10, 7), nullable=False, server_default=text("0.0"))  # 单价，所有LLM的计算方式统一为CNY
    message_price_unit = Column(
        Numeric(10, 4),
        nullable=False,
        server_default=text("0"),
    )  # 价格单位，值为1000代表1000token对应的单价

    # LLM生成内容相关(生成内容)
    answer = Column(Text, nullable=False, server_default=text("''::text"))  # LLM生成的答案内容，值和thought保持一致
    answer_token_count = Column(Integer, nullable=False, server_default=text("0"))  # LLM生成答案消耗token数
    answer_unit_price = Column(Numeric(10, 7), nullable=False, server_default=text("0.0"))  # 单价，所有LLM的计算方式统一为CNY
    answer_price_unit = Column(
        Numeric(10, 4),
        nullable=False,
        server_default=text("0.0"),
    )  # 价格单位，值为1000代表1000token对应的单价

    # Agent推理观察统计相关
    total_token_count = Column(Integer, nullable=False, server_default=text("0"))  # 总消耗token
    total_price = Column(Numeric(10, 7), nullable=False, server_default=text("0.0"))  # 总消耗
    latency = Column(Float, nullable=False, server_default=text("0.0"))  # 推理观察步骤耗时

    # 时间相关信息
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text('CURRENT_TIMESTAMP(0)'),
        server_onupdate=text('CURRENT_TIMESTAMP(0)'),
        default=_utcnow_naive,
    )  # 更新时间
    created_at = Column(DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP(0)'))  # 创建时间


class ConversationSegment(Base):
    """会话上下文分段（持久化边界 + 章摘要 + 本段事实）。"""

    __tablename__ = "conversation_segment"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_conversation_segment_id"),
        UniqueConstraint(
            "conversation_id", "seq", name="uq_conversation_segment_conversation_seq"
        ),
        Index("conversation_segment_conversation_idx", "conversation_id", "seq"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    conversation_id = Column(UUID, nullable=False)
    seq = Column(Integer, nullable=False)
    start_message_id = Column(UUID, nullable=True)
    end_message_id = Column(UUID, nullable=False)
    summary = Column(Text, nullable=False, server_default=text("''::text"))
    facts = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    token_count = Column(Integer, nullable=False, server_default=text("0"))
    # pressure / messages / tokens / age / force / manual / degraded / migration
    trigger = Column(String(32), nullable=False, server_default=text("''"))
    created_at = Column(
        DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP(0)')
    )


class TaskSession(Base):
    """子任务持久投影；执行态权威仍是 SubtaskRegistry（Redis）。"""

    __tablename__ = "task_session"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_task_session_id"),
        UniqueConstraint(
            "root_conversation_id",
            "parent_message_id",
            "task_id",
            name="uq_task_session_root_message_task",
        ),
        Index("task_session_root_message_idx", "root_conversation_id", "parent_message_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    root_conversation_id = Column(UUID, nullable=False)
    parent_message_id = Column(UUID, nullable=False)
    task_id = Column(String(64), nullable=False)
    agent_id = Column(String(64), nullable=True)
    agent_name = Column(String(128), nullable=True)
    status = Column(String(16), nullable=False, server_default=text("'pending'"))
    summary = Column(Text, nullable=False, server_default=text("''::text"))
    result_payload = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    child_conversation_id = Column(UUID, nullable=True)
    depth = Column(Integer, nullable=False, server_default=text("1"))
    tokens = Column(Integer, nullable=False, server_default=text("0"))
    cost = Column(Numeric(12, 7), nullable=False, server_default=text("0"))
    # 工作项生命周期投影（2026-11-03）
    work_item_id = Column(UUID, nullable=True)
    created_at = Column(
        DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP(0)')
    )
    ended_at = Column(DateTime, nullable=True)


class ContextArtifact(Base):
    """超长工具结果全文（artifact 化）：prompt 只放摘要 + id，按需回读。"""

    __tablename__ = "context_artifact"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_context_artifact_id"),
        Index("context_artifact_conversation_idx", "conversation_id", "created_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    conversation_id = Column(UUID, nullable=False)
    message_id = Column(UUID, nullable=True)
    tool_call_id = Column(String(128), nullable=False, server_default=text("''"))
    tool_name = Column(String(128), nullable=False, server_default=text("''"))
    content = Column(Text, nullable=False)
    size_bytes = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(
        DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP(0)')
    )
