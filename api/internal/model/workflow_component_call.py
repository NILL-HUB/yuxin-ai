"""工作流组件调用记录（30 天去留决策与组件目录统计）。

只记录一次组件调用的结果与耗时，不保存输入输出内容（避免落用户数据）。
任何写入失败都不得影响工作流执行（best-effort）。
"""

from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    UUID,
    text,
)

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class WorkflowComponentCall(Base):
    __tablename__ = "workflow_component_call"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_workflow_component_call_id"),
        Index(
            "workflow_component_call_workflow_created_idx",
            "workflow_id",
            "created_at",
        ),
        Index("workflow_component_call_created_idx", "created_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    workflow_id = Column(UUID, nullable=False)
    version = Column(Integer, nullable=True)
    account_id = Column(UUID, nullable=True)
    app_id = Column(UUID, nullable=True)
    # succeeded / failed
    status = Column(String(16), nullable=False, server_default=text("'succeeded'::character varying"))
    error_code = Column(String(64), nullable=False, server_default=text("''::character varying"))
    latency_ms = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
