from __future__ import annotations

from datetime import UTC, datetime
import uuid

from sqlalchemy import (
    Column,
    UUID,
    String,
    Text,
    Integer,
    DateTime,
    Boolean,
    PrimaryKeyConstraint,
    Index,
    ForeignKey,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    """返回无时区的 UTC 时间，兼容数据库 DateTime 列。"""
    return datetime.now(UTC).replace(tzinfo=None)


class SkillPackage(Base):
    """技能包基础信息。"""

    __tablename__ = "skill_package"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_skill_package_id"),
        UniqueConstraint("source_key", name="uq_skill_package_source_key"),
        Index("skill_package_source_key_idx", "source_key"),
        Index("skill_package_category_idx", "category"),
        Index("skill_package_enabled_idx", "enabled"),
        Index("skill_package_owner_account_idx", "owner_account_id"),
        Index("skill_package_current_version_idx", "current_version"),
        Index("skill_package_task_keywords_idx", "task_keywords", postgresql_using="gin"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False)
    source_key = Column(String(255), nullable=False, server_default=text("''::character varying"))
    source_path = Column(String(1024), nullable=False, server_default=text("''::character varying"))
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    label = Column(String(255), nullable=False, server_default=text("''::character varying"))
    icon = Column(String(1024), nullable=False, server_default=text("''::character varying"))
    description = Column(Text, nullable=False, server_default=text("''::text"))
    category = Column(String(255), nullable=False, server_default=text("''::character varying"))
    tags = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    capabilities = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    task_keywords = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))  # 任务关键词列表，用于 ToolSelector 关键词快速匹配
    # 能力指纹（2026-12-03）：召回与判断用的**内部索引**，用户不可见。
    # 形状见 `internal.core.skills.skill_catalog.SkillFingerprint`：
    #   {positioning, capabilities[], boundaries[], required_capabilities[]}
    # 为什么不能复用 capabilities 列：那一列是 "key→enabled" 的词面开关映射
    # （见 skill_service._derive_local_task_keywords），语义完全不同。
    # 为空 dict 表示"尚未生成指纹"——选择器此时回退到 name/description 旧口径。
    fingerprint = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    executor_type = Column(String(64), nullable=False, server_default=text("'scf'::character varying"))
    # 归属：NULL = 平台技能（所有人可用）；非空 = 用户私有技能（仅本人可见/可绑定，
    # 他人只能通过引用该技能的已发布 App 间接使用）
    owner_account_id = Column(UUID(as_uuid=True), nullable=True)
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    current_version = Column(Integer, nullable=False, server_default=text("1"))
    latest_source_version = Column(Integer, nullable=False, server_default=text("1"))
    source_checksum = Column(String(128), nullable=False, server_default=text("''::character varying"))
    sync_status = Column(String(64), nullable=False, server_default=text("'pending'::character varying"))
    sync_error = Column(Text, nullable=False, server_default=text("''::text"))
    published_at = Column(DateTime, nullable=True)
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))

    versions = relationship(
        "SkillPackageVersion",
        back_populates="skill_package",
        lazy="selectin",
        order_by=lambda: SkillPackageVersion.version.desc(),
    )


class SkillPackageVersion(Base):
    """技能包版本历史表。"""

    __tablename__ = "skill_package_version"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_skill_package_version_id"),
        UniqueConstraint("skill_package_id", "version", name="uq_skill_package_version_package_version"),
        Index("skill_package_version_skill_package_id_idx", "skill_package_id"),
        Index("skill_package_version_version_idx", "version"),
        Index("skill_package_version_sync_status_idx", "sync_status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False)
    skill_package_id = Column(UUID, ForeignKey("skill_package.id"), nullable=False)
    version = Column(Integer, nullable=False, server_default=text("1"))
    manifest = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    bundle = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    checksum = Column(String(128), nullable=False, server_default=text("''::character varying"))
    sync_status = Column(String(64), nullable=False, server_default=text("'pending'::character varying"))
    sync_error = Column(Text, nullable=False, server_default=text("''::text"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))

    skill_package = relationship("SkillPackage", back_populates="versions", lazy="joined")
