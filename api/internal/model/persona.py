"""合伙人分身（Persona）数据模型。

设计边界：
- `App` 仍是唯一运行时定义（提示词/工具/知识库/模型），本模块只存「市场/商业/审核」
  状态，避免把价格、曝光、审核、收益等字段塞进平台共用的 app 表。
- `persona_version` 指向发布时的 `app_config_version` 快照；已发布版本不可变，
  编辑产生新版本，避免线上调用被静默改变。
"""
from datetime import UTC, datetime
import uuid

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    UUID,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    """无时区 UTC 时间，与现有模型保持一致。"""
    return datetime.now(UTC).replace(tzinfo=None)


class PersonaListing(Base):
    """分身市场状态（与 App 1:1）。"""

    __tablename__ = "persona_listing"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_persona_listing_id"),
        UniqueConstraint("app_id", name="uq_persona_listing_app_id"),
        Index("persona_listing_creator_idx", "creator_account_id"),
        Index("persona_listing_status_idx", "status"),
        Index("persona_listing_visibility_idx", "visibility"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False)
    app_id = Column(UUID(as_uuid=True), ForeignKey("app.id"), nullable=False)
    creator_account_id = Column(UUID(as_uuid=True), ForeignKey("account.id"), nullable=False)
    # draft / pending_review / published / rejected / offline
    status = Column(String(32), nullable=False, server_default=text("'draft'::character varying"))
    # cold / normal / boosted / demoted
    visibility = Column(String(32), nullable=False, server_default=text("'cold'::character varying"))
    price_credits = Column(Integer, nullable=False, server_default=text("0"))
    quality_score = Column(Float, nullable=False, server_default=text("70.0"))
    total_calls = Column(Integer, nullable=False, server_default=text("0"))
    total_revenue_credits = Column(Integer, nullable=False, server_default=text("0"))
    current_version = Column(Integer, nullable=False, server_default=text("0"))
    review_note = Column(Text, nullable=False, server_default=text("''::text"))
    published_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))
    updated_at = Column(
        DateTime,
        nullable=False,
        default=_utcnow_naive,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
    )

    app = relationship("App", lazy="joined")
    creator = relationship("Account", lazy="joined")
    versions = relationship("PersonaVersion", back_populates="listing", lazy="dynamic")


class PersonaVersion(Base):
    """分身版本快照（方法论 + 能力包 + 价格）。

    `app_config_version_id` 指向发布时的运行时配置历史；草稿阶段可为空，
    发布时由 `AppService` 的发布链路生成。
    """

    __tablename__ = "persona_version"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_persona_version_id"),
        UniqueConstraint("listing_id", "version", name="uq_persona_version_listing_version"),
        Index("persona_version_listing_idx", "listing_id"),
        Index("persona_version_status_idx", "status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False)
    listing_id = Column(UUID(as_uuid=True), ForeignKey("persona_listing.id"), nullable=False)
    version = Column(Integer, nullable=False, server_default=text("1"))
    app_config_version_id = Column(UUID(as_uuid=True), nullable=True)
    # 用户可见元数据快照：一键回滚必须连名称/简介/图标一起恢复，
    # 否则会出现「运行时回到 v1、市场仍显示 v2 名字」的版本错位。
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    description = Column(Text, nullable=False, server_default=text("''::text"))
    icon = Column(Text, nullable=False, server_default=text("''::text"))
    methodology = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    capabilities = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # 绑定的 Skills（skill_package.id 列表；用户私有技能随分身发布，他人只能经分身间接使用）
    skills = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # 绑定的平台工作流（workflow.id 列表，L2 多步编排）
    workflows = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # 知识库与开场白也必须随版本快照：回滚后再次编辑要基于回滚版本，而不是最新草稿。
    knowledge_base_ids = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    opening_statement = Column(Text, nullable=False, server_default=text("''::text"))
    opening_questions = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    price_credits = Column(Integer, nullable=False, server_default=text("0"))
    # draft / pending_review / published / rejected / superseded
    status = Column(String(32), nullable=False, server_default=text("'draft'::character varying"))
    changelog = Column(Text, nullable=False, server_default=text("''::text"))
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))
    updated_at = Column(
        DateTime,
        nullable=False,
        default=_utcnow_naive,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
    )
    published_at = Column(DateTime, nullable=True)

    listing = relationship("PersonaListing", back_populates="versions")


class PersonaCapability(Base):
    """面向用户展示的能力包（不是原始工具）。

    工具引用使用 AppConfig 的 tools 结构（type/provider_id/tool_id/params），
    发布时解析为快照，运行时按当前目录与工具治理二次校验。
    """

    __tablename__ = "persona_capability"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_persona_capability_id"),
        UniqueConstraint("key", name="uq_persona_capability_key"),
        Index("persona_capability_enabled_idx", "enabled"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False)
    key = Column(String(64), nullable=False)
    name = Column(String(128), nullable=False)
    description = Column(Text, nullable=False, server_default=text("''::text"))
    icon = Column(String(64), nullable=False, server_default=text("''::character varying"))
    tools = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # safe / medium / high
    risk_level = Column(String(16), nullable=False, server_default=text("'safe'::character varying"))
    allowed_for_persona = Column(Boolean, nullable=False, server_default=text("true"))
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    sort_order = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))
    updated_at = Column(
        DateTime,
        nullable=False,
        default=_utcnow_naive,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
    )


class PersonaCall(Base):
    """分身调用记录（计费对账 + 质量分 + 防刷依据）。"""

    __tablename__ = "persona_call"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_persona_call_id"),
        Index("persona_call_listing_created_idx", "listing_id", "created_at"),
        Index("persona_call_caller_created_idx", "caller_account_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False)
    listing_id = Column(UUID(as_uuid=True), ForeignKey("persona_listing.id"), nullable=False)
    version_id = Column(UUID(as_uuid=True), nullable=True)
    caller_account_id = Column(UUID(as_uuid=True), ForeignKey("account.id"), nullable=False)
    # success / failed / timeout
    status = Column(String(16), nullable=False, server_default=text("'success'::character varying"))
    credits_charged = Column(Integer, nullable=False, server_default=text("0"))
    creator_credits = Column(Integer, nullable=False, server_default=text("0"))
    latency_ms = Column(Integer, nullable=False, server_default=text("0"))
    # 1 赞 / -1 踩 / 0 未评价
    rating = Column(Integer, nullable=False, server_default=text("0"))
    query_preview = Column(Text, nullable=False, server_default=text("''::text"))
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))


class PersonaReview(Base):
    """审核记录（机器审核 + 人工审核）。"""

    __tablename__ = "persona_review"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_persona_review_id"),
        Index("persona_review_listing_idx", "listing_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, nullable=False)
    listing_id = Column(UUID(as_uuid=True), ForeignKey("persona_listing.id"), nullable=False)
    version_id = Column(UUID(as_uuid=True), nullable=True)
    # auto / human
    stage = Column(String(16), nullable=False, server_default=text("'auto'::character varying"))
    # approved / rejected / pending
    decision = Column(String(16), nullable=False, server_default=text("'pending'::character varying"))
    reasons = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    reviewer_admin_id = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, server_default=text("CURRENT_TIMESTAMP(0)"))
