from sqlalchemy import (
    Column,
    UUID,
    String,
    Integer,
    Boolean,
    Text,
    DateTime,
    PrimaryKeyConstraint,
    text,
    Index,
    ForeignKey,
)
from sqlalchemy.orm import relationship
from sqlalchemy.dialects.postgresql import JSONB
from datetime import UTC, datetime
from uuid import uuid4

from internal.extension.database_extension import db
from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    """返回无时区的 UTC 时间，兼容数据库 DateTime 列且避免 utcnow 退化警告。"""
    return datetime.now(UTC).replace(tzinfo=None)
class ApiToolProvider(Base):
    """API工具提供者模型"""
    __tablename__ = "api_tool_provider"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_api_tool_provider_id"),
        Index("api_tool_provider_account_id_idx", "account_id"),
        Index("api_tool_provider_name_idx", "name"),
    )

    id = Column(UUID, nullable=False, default=uuid4, server_default=text('uuid_generate_v4()'))
    account_id = Column(UUID, ForeignKey('account.id'), nullable=True)
    created_by_admin = Column(UUID, ForeignKey('admin_user.id'), nullable=True)  # 创建管理员id（管理端创建时记录）
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    icon = Column(String(255), nullable=False, server_default=text("''::character varying"))
    description = Column(Text, nullable=False, server_default=text("''::text"))
    openapi_schema = Column(Text, nullable=False, server_default=text("''::text"))
    headers = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # 资源池行（model_pool_config.id, model_type='api_tool'）；为空时运行时回退旧 headers
    resource_id = Column(String(36), nullable=True)
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text('CURRENT_TIMESTAMP(0)'),
        server_onupdate=text('CURRENT_TIMESTAMP(0)'),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP(0)'))

    # 关系定义
    account = relationship("Account", foreign_keys=[account_id], lazy="joined")

    @property
    def tools(self) -> list["ApiTool"]:
        return db.session.query(ApiTool).filter_by(provider_id=self.id).all()


class ApiTool(Base):
    """API工具表"""
    __tablename__ = "api_tool"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_api_tool_id"),
        Index("api_tool_account_id_idx", "account_id"),
        Index("api_tool_provider_id_idx", "provider_id"),
        Index("api_tool_name_idx", "name"),
        Index("api_tool_task_keywords_idx", "task_keywords", postgresql_using="gin"),
    )

    id = Column(UUID, nullable=False, default=uuid4, server_default=text('uuid_generate_v4()'))
    account_id = Column(UUID, nullable=True)
    provider_id = Column(UUID, nullable=False)
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    description = Column(Text, nullable=False, server_default=text("''::text"))
    url = Column(String(255), nullable=False, server_default=text("''::character varying"))
    method = Column(String(255), nullable=False, server_default=text("''::character varying"))
    parameters = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # 输出 schema（用于 Agent 选择工具时判断输出形态，可选字段）
    output_schema = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    task_keywords = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))  # 任务关键词列表，用于 ToolSelector 关键词快速匹配（方案A）
    # 执行引擎（2026-12-10）：http=通用 HTTP 工具（默认）；search=搜索端点，
    # 执行走 web_search.SEARCH_PROVIDER_ADAPTERS 的专用适配器（响应需归一化为
    # {title,url,snippet}，不能交给模型解析各家 JSON）。
    engine = Column(String(32), nullable=False, server_default=text("'http'::character varying"))
    # engine='search' 时对应的适配器键（bocha / deepseek / ddgs / …）
    adapter_key = Column(String(64), nullable=False, server_default=text("''::character varying"))
    # 搜索端点降级链顺序（沿用原 model_pool_config.priority 语义：数值越大越优先）
    priority = Column(Integer, nullable=False, server_default=text("0"))
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text('CURRENT_TIMESTAMP(0)'),
        server_onupdate=text('CURRENT_TIMESTAMP(0)'),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP(0)'))

    @property
    def provider(self) -> "ApiToolProvider":
        """只读属性，返回当前工具关联/归属的工具提供者信息"""
        return db.session.query(ApiToolProvider).get(self.provider_id)
