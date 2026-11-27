"""外部工具目录项（只存元数据，不执行、不存密钥）。

与「已安装实例」严格分离：
- 本表 = 「知道有这个工具」，来自外部 registry 或人工登记；
- `mcp_provider` / `skill_package` / `cli_provider` = 「已安装且校验过」。

安装是审批后的独立动作，目录层永远不下载代码、不连接第三方服务、不保存凭证。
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
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ToolSourceCatalog(Base):
    __tablename__ = "tool_source_catalog"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_tool_source_catalog_id"),
        UniqueConstraint("source", "external_id", name="uq_tool_source_catalog_source_external"),
        Index("tool_source_catalog_status_idx", "status"),
        Index("tool_source_catalog_kind_idx", "kind"),
        Index("tool_source_catalog_name_idx", "name"),
        Index("tool_source_catalog_fetched_idx", "fetched_at"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    # 来源标识：mcp_registry / smithery / modelscope / manual / vendor_official
    source = Column(String(64), nullable=False)
    # 工具类型：mcp / skill（Skills 与 MCP 共用目录与获取提案审批链）
    kind = Column(
        String(32), nullable=False, server_default=text("'mcp'::character varying")
    )
    # 源内唯一标识（官方 registry 是命名空间化的 server name）
    external_id = Column(String(512), nullable=False)
    name = Column(String(256), nullable=False, server_default=text("''::character varying"))
    title = Column(String(256), nullable=False, server_default=text("''::character varying"))
    description = Column(Text, nullable=False, server_default=text("''"))
    # remote / stdio / package
    transport_kind = Column(String(32), nullable=False, server_default=text("''::character varying"))
    # remotes[] / packages[] 原样保留，安装时再解释
    transport_spec = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    repository_url = Column(String(512), nullable=False, server_default=text("''::character varying"))
    version = Column(String(64), nullable=False, server_default=text("''::character varying"))
    is_latest = Column(Boolean, nullable=False, server_default=text("false"))
    # 源侧是否验证发布者归属（官方 registry 的命名空间验证，不等于安全审计）
    publisher_verified = Column(Boolean, nullable=False, server_default=text("false"))
    publisher_name = Column(String(256), nullable=False, server_default=text("''::character varying"))
    # 是否要求密钥 / 是否本地执行 / 是否含写操作等静态推断
    risk_hints = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # 聚合许可备注（如某源明确禁止转载时记录，禁止入库其数据）
    license_note = Column(Text, nullable=False, server_default=text("''"))
    # discovered / approved / installed / rejected / stale
    status = Column(String(32), nullable=False, server_default=text("'discovered'::character varying"))
    # 安装后回填的实例标识（mcp_provider.id / skill_package.id / cli_provider.id）
    installed_provider_id = Column(String(128), nullable=True)
    fetched_at = Column(DateTime, nullable=False, default=_utcnow_naive)
    last_seen_at = Column(DateTime, nullable=False, default=_utcnow_naive)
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


class ToolCatalogSourceState(Base):
    """目录源同步游标（增量拉取与失败重试用）。"""

    __tablename__ = "tool_catalog_source_state"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_tool_catalog_source_state_id"),
        UniqueConstraint("source", name="uq_tool_catalog_source_state_source"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    source = Column(String(64), nullable=False)
    cursor = Column(String(512), nullable=False, server_default=text("''::character varying"))
    last_synced_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=False, server_default=text("''"))
    item_count = Column(Integer, nullable=False, server_default=text("0"))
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
