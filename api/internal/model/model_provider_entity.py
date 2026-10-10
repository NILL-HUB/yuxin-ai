# api/internal/model/model_provider_entity.py
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Index,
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


class ModelProviderConfig(Base):
    """模型供应商配置表 — 存储供应商元数据与统一 base_url"""
    __tablename__ = "model_provider_config"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_model_provider_config_id"),
        Index("ix_model_provider_config_name", "name", unique=True),
        Index("ix_model_provider_config_status", "status"),
    )

    id = Column(UUID, nullable=False, default=uuid4, server_default=text("uuid_generate_v4()"))
    name = Column(String(128), nullable=False)
    label = Column(String(255), nullable=False, server_default=text("''::character varying"))
    description = Column(Text, nullable=True)
    icon = Column(String(512), nullable=True)
    background = Column(String(32), nullable=False, server_default=text("'#FFFFFF'::character varying"))
    default_base_url = Column(String(512), nullable=False)
    # is_full_url=true 时 default_base_url 为完整 endpoint（含 /chat/completions 等），
    # 运行时转换为 langchain 所需的 base_url（去掉尾部路径后缀）；false 时填到 /v1 级
    is_full_url = Column(Boolean, nullable=False, server_default=text("false"))
    supported_model_types = Column(JSONB, nullable=False, server_default=text("'[\"chat\"]'::jsonb"))
    # provider 级自定义请求头（admin 可配）：调用该 provider 的所有模型时合并进
    # default_headers（模型级同名头优先）；值支持 {session_id} 占位符（进程级稳定会话标识，
    # 供网关路由/缓存亲和，如 opencode 的 x-opencode-session）。
    # 供应商特殊头在此声明，不为新供应商改代码（替代历史上的 provider 硬编码分支）。
    extra_headers = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    status = Column(String(32), nullable=False, server_default=text("'active'::character varying"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))
