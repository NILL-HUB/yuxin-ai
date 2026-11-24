"""工具与工具子池的成员关系（唯一事实源：谁属于哪个工具池）。

与 `sub_pool_definition` 配合使用：池定义描述「有哪些工具池」，本表描述
「某个工具（builtin/api/mcp/...）属于哪些工具池」。当前运行时唯一强语义是
`pool_type='tool' + name='local_device'`：该池内的工具需要用户设备执行，
云端会话装配时整池排除（见 `ToolSubPoolService` / `filter_tools_for_execution_target`）。

迁移：`7d3f9a1c5e2b_tool_sub_pool_member.py`（建表 + 播种本地工具集）。
"""
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    UUID,
    text,
)

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ToolSubPoolMember(Base):
    """工具子池成员：sub_pool_id + tool_kind + tool_name 唯一。"""

    __tablename__ = "tool_sub_pool_member"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_tool_sub_pool_member_id"),
        UniqueConstraint(
            "sub_pool_id", "tool_kind", "tool_name", name="uq_tool_sub_pool_member_binding"
        ),
        Index("tool_sub_pool_member_tool_idx", "tool_kind", "tool_name"),
    )

    id = Column(UUID, nullable=False, default=uuid4, server_default=text("uuid_generate_v4()"))
    sub_pool_id = Column(
        UUID,
        ForeignKey(
            "sub_pool_definition.id",
            name="fk_tool_sub_pool_member_sub_pool_id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    # 工具来源类型：builtin / api_tool / mcp / cli / skill ...
    tool_kind = Column(String(32), nullable=False, server_default=text("'builtin'::character varying"))
    tool_name = Column(String(255), nullable=False)
    created_at = Column(
        DateTime,
        nullable=False,
        default=_utcnow_naive,
        server_default=text("CURRENT_TIMESTAMP(0)"),
    )
