"""工具级调用日聚合（排序权重、淘汰判定、自动审批证据的唯一数据源）。

为什么需要它：`ToolRanker` 的 success_rate/health/avg_latency 三项权重合计 55%，
但此前全仓没有任何写入点，排序实际退化为「关键词命中 + 成本」。同时淘汰机制与
自动审批都需要「这个工具最近用了多少次、成功率多少」这类可计算证据。

数据来源：`audit_log` 中 `action='tool_invocation'` 的 `after_data`，由
`ToolUsageService.rollup_day()` 按天聚合写入。只存计数与耗时，不存输入输出。
"""

from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    UUID,
    UniqueConstraint,
    text,
)

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ToolUsageDaily(Base):
    __tablename__ = "tool_usage_daily"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_tool_usage_daily_id"),
        UniqueConstraint("tool_id", "stat_date", name="uq_tool_usage_daily_tool_date"),
        Index("tool_usage_daily_stat_date_idx", "stat_date"),
        Index("tool_usage_daily_source_type_idx", "source_type"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    tool_id = Column(String(160), nullable=False)
    source_type = Column(String(64), nullable=False, server_default=text("''::character varying"))
    tool_name = Column(String(256), nullable=False, server_default=text("''::character varying"))
    runtime_name = Column(String(256), nullable=False, server_default=text("''::character varying"))
    stat_date = Column(Date, nullable=False)
    call_count = Column(Integer, nullable=False, server_default=text("0"))
    success_count = Column(Integer, nullable=False, server_default=text("0"))
    failure_count = Column(Integer, nullable=False, server_default=text("0"))
    blocked_count = Column(Integer, nullable=False, server_default=text("0"))
    avg_latency_ms = Column(Integer, nullable=False, server_default=text("0"))
    max_latency_ms = Column(Integer, nullable=False, server_default=text("0"))
    distinct_accounts = Column(Integer, nullable=False, server_default=text("0"))
    last_called_at = Column(DateTime, nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=_utcnow_naive,
        server_default=text("CURRENT_TIMESTAMP(0)"),
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        default=_utcnow_naive,
        server_default=text("CURRENT_TIMESTAMP(0)"),
    )
