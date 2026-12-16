from datetime import UTC, datetime

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, PrimaryKeyConstraint, String, Text, UUID, text
from sqlalchemy.dialects.postgresql import JSONB
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import relationship

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# 知识库名称长度上限：与 knowledge_base.name 的 varchar(255) 严格对齐。
# 服务层校验以此常量为唯一来源，避免「校验口径与 DB 列宽脱节」导致超长名称
# 通过校验后在 DB 层截断/报错（P1：300 字符建库直接 500）。
KNOWLEDGE_BASE_NAME_MAX_LENGTH = 255


class KnowledgeBase(Base):
    __tablename__ = "knowledge_base"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_knowledge_base_id"),
        Index("knowledge_base_scope_idx", "knowledge_scope"),
        Index("knowledge_base_owner_account_scope_idx", "owner_account_id", "knowledge_scope"),
        Index("knowledge_base_owner_admin_scope_idx", "owner_admin_user_id", "knowledge_scope"),
        Index("knowledge_base_target_tenant_idx", "target_tenant_id"),
        Index("knowledge_base_target_project_idx", "target_project_id"),
        Index("knowledge_base_base_type_idx", "base_type"),
        Index("knowledge_base_storage_location_idx", "storage_location"),
        # 系统预置成品库每账号至多一个（部分唯一索引，只约束 render_output）
        Index(
            "knowledge_base_render_output_uniq",
            "owner_account_id",
            unique=True,
            postgresql_where=text("created_from = 'render_output'"),
        ),
        # 系统托管「我的资产」库每账号至多一个
        Index(
            "knowledge_base_my_assets_uniq",
            "owner_account_id",
            unique=True,
            postgresql_where=text("created_from = 'my_assets'"),
        ),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    description = Column(Text, nullable=False, server_default=text("''::text"))
    knowledge_scope = Column(String(64), nullable=False, server_default=text("'user_content'::character varying"))
    # 板块类型：决定允许上传的媒体类型（服务端硬约束）；存量库默认 mixed
    base_type = Column(String(32), nullable=False, server_default=text("'mixed'::character varying"))
    # 存储位置：cloud（云端对象存储，默认）| local（用户本机磁盘，**不占云端容量**）。
    # 为什么单独一维：base_type 管"允许什么媒体类型"，存储位置管"文件放哪"——
    # 本地库的文件只存在于用户电脑上（走桌面端读写），服务端只存路径与元数据；
    # 解析需要字节时按需从本机拉取（见 knowledge_media_extractor_service）。
    storage_location = Column(
        String(16), nullable=False, server_default=text("'cloud'::character varying")
    )
    # 本机库的**归属设备**（2026-10-17 用户设计）：本地库 = 设备私有——用户端按请求
    # 设备过滤可见性（换设备看不到）；Agent 经会话绑定设备仍可跨设备访问（"手机端
    # 控制本机"时小钰能找到本机内容）。空串 = 未记录 / 云端库。
    local_device_id = Column(
        String(128), nullable=False, server_default=text("''::character varying")
    )
    # 本机库的自定义存储根目录（空串 = 桌面端默认根，见 local_kb_storage_service）。
    # 桌面端读写该库文件时以它为根做越界校验（bridge 的 root 参数）。
    local_root = Column(Text, nullable=False, server_default=text("''::text"))
    # 分区模式：none / date_month / date_day / custom
    partition_mode = Column(String(32), nullable=False, server_default=text("'none'::character varying"))
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=True)
    owner_admin_user_id = Column(UUID, ForeignKey("admin_user.id"), nullable=True)
    operation_context = Column(String(64), nullable=False, server_default=text("'user'::character varying"))
    visibility_scope = Column(String(64), nullable=False, server_default=text("'private'::character varying"))
    target_tenant_id = Column(UUID, nullable=True)
    target_project_id = Column(UUID, nullable=True)
    created_from = Column(String(64), nullable=False, server_default=text("'manual_upload'::character varying"))
    settings = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    # 知识库绑定的 embedding 模型 ID（FK → resource_pool_config.id）
    # 为空时使用系统默认 embedding 模型（priority 最高的 active 模型）
    # 非空时按此模型维度路由到对应的 knowledge_segment_embedding_{dim} 表
    embedding_model_id = Column(UUID, ForeignKey("resource_pool_config.id"), nullable=True)
    updated_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), server_onupdate=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))

    owner_account = relationship("Account", foreign_keys=[owner_account_id], lazy="joined")
    owner_admin_user = relationship("AdminUser", foreign_keys=[owner_admin_user_id], lazy="joined")
    embedding_model = relationship("ResourcePoolConfig", foreign_keys=[embedding_model_id], lazy="joined")


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_document"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_knowledge_document_id"),
        Index("knowledge_document_base_id_idx", "knowledge_base_id"),
        Index("knowledge_document_owner_account_idx", "owner_account_id"),
        Index("knowledge_document_source_idx", "source_type", "source_id"),
        Index("knowledge_document_status_idx", "status"),
        Index("knowledge_document_partition_idx", "partition_id"),
        Index("knowledge_document_media_type_idx", "media_type"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    knowledge_base_id = Column(UUID, ForeignKey("knowledge_base.id"), nullable=False)
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=True)
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    content_type = Column(String(64), nullable=False, server_default=text("'document'::character varying"))
    source_type = Column(String(64), nullable=False, server_default=text("'manual_upload'::character varying"))
    source_id = Column(String(255), nullable=False, server_default=text("''::character varying"))
    upload_file_id = Column(UUID, nullable=True)
    # 所属分区（两级树，可为空表示未归分区）；分区被删时置空而非级联删素材
    partition_id = Column(UUID, ForeignKey("knowledge_partition.id", ondelete="SET NULL"), nullable=True)
    # 媒体类型：document / image / video / audio
    media_type = Column(String(32), nullable=False, server_default=text("'document'::character varying"))
    # 解析档位与产物索引：{"tier1": {...}, "tier2": {...}, "frames": [...]}
    parse_profile = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    metadata_ = Column("metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    character_count = Column(Integer, nullable=False, server_default=text("0"))
    token_count = Column(Integer, nullable=False, server_default=text("0"))
    status = Column(String(64), nullable=False, server_default=text("'waiting'::character varying"))
    error = Column(Text, nullable=False, server_default=text("''::text"))
    updated_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), server_onupdate=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))

    knowledge_base = relationship("KnowledgeBase", lazy="joined")


class KnowledgeSegment(Base):
    __tablename__ = "knowledge_segment"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_knowledge_segment_id"),
        Index("knowledge_segment_base_id_idx", "knowledge_base_id"),
        Index("knowledge_segment_document_id_idx", "knowledge_document_id"),
        Index("knowledge_segment_owner_account_idx", "owner_account_id"),
        Index("knowledge_segment_status_idx", "status"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    knowledge_base_id = Column(UUID, ForeignKey("knowledge_base.id"), nullable=False)
    knowledge_document_id = Column(UUID, ForeignKey("knowledge_document.id"), nullable=False)
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=True)
    position = Column(Integer, nullable=False, server_default=text("1"))
    content = Column(Text, nullable=False, server_default=text("''::text"))
    keywords = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    metadata_ = Column("metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    character_count = Column(Integer, nullable=False, server_default=text("0"))
    token_count = Column(Integer, nullable=False, server_default=text("0"))
    hit_count = Column(Integer, nullable=False, server_default=text("0"))
    status = Column(String(64), nullable=False, server_default=text("'waiting'::character varying"))
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    # pgvector 向量列（HNSW 索引）
    embedding = Column(Vector(1536), nullable=True)
    updated_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), server_onupdate=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))

    knowledge_base = relationship("KnowledgeBase", lazy="joined")
    knowledge_document = relationship("KnowledgeDocument", lazy="joined")


class UserMemory(Base):
    __tablename__ = "user_memory"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_user_memory_id"),
        Index("user_memory_owner_type_idx", "owner_account_id", "memory_type"),
        Index("user_memory_status_idx", "status"),
        # 按主体类型 + 管理员 + Agent 检索（P3b 读路径切换后使用）
        Index("user_memory_owner_admin_idx", "owner_admin_user_id"),
        Index("user_memory_owner_agent_idx", "owner_agent_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    # 归属账号（owner_type='user' 时非空；admin 主体为 NULL，见 P3c-1 迁移 z3c4d5e6f7a8）
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=True)
    # 主体类型（设计 §8）：'user' | 'admin'；存量全为 'user'
    owner_type = Column(
        String(16), nullable=False, server_default=text("'user'::character varying")
    )
    # 管理员主体（owner_type='admin' 时非空；与知识库 owner_admin_user_id 同义）
    owner_admin_user_id = Column(UUID, ForeignKey("admin_user.id"), nullable=True)
    # Agent 主体（设计 §3 L1：admin_user_id + agent_id 两级隔离）
    # SET NULL：Agent 注销后记忆/资产保留可追溯（2026-11-30 修「Agent 删不掉变僵尸」）
    owner_agent_id = Column(
        UUID, ForeignKey("admin_agent.id", ondelete="SET NULL"), nullable=True
    )
    memory_type = Column(String(64), nullable=False, server_default=text("'preference'::character varying"))
    content = Column(Text, nullable=False, server_default=text("''::text"))
    confidence = Column(Integer, nullable=False, server_default=text("0"))
    status = Column(String(64), nullable=False, server_default=text("'active'::character varying"))
    created_from = Column(String(64), nullable=False, server_default=text("'conversation_memory'::character varying"))
    metadata_ = Column("metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    embedding_node_id = Column(String(255), nullable=True)
    # pgvector 向量列（HNSW 索引）
    embedding = Column(Vector(1536), nullable=True)
    scope = Column(String(64), nullable=False, server_default=text("'global'::character varying"))
    source_conversation_ids = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    last_used_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), server_onupdate=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))


class ExternalDataSource(Base):
    __tablename__ = "external_data_source"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_external_data_source_id"),
        Index("external_data_source_owner_type_idx", "owner_account_id", "source_type"),
        Index("external_data_source_base_id_idx", "knowledge_base_id"),
        Index("external_data_source_auth_status_idx", "authorization_status"),
        Index("external_data_source_sync_status_idx", "sync_status"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=True)
    owner_admin_user_id = Column(UUID, ForeignKey("admin_user.id"), nullable=True)
    knowledge_base_id = Column(UUID, ForeignKey("knowledge_base.id"), nullable=True)
    source_type = Column(String(64), nullable=False)
    source_name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    authorization_status = Column(String(64), nullable=False, server_default=text("'pending'::character varying"))
    sync_status = Column(String(64), nullable=False, server_default=text("'idle'::character varying"))
    sync_cursor = Column(String(1024), nullable=False, server_default=text("''::character varying"))
    last_synced_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=False, server_default=text("''::text"))
    config = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    updated_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), server_onupdate=text("CURRENT_TIMESTAMP(0)"), default=_utcnow_naive)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))

    knowledge_base = relationship("KnowledgeBase", lazy="joined")


class MemoryMediaAsset(Base):
    """多模态记忆的媒体资产（原文保真层，2026-11-28）。

    为什么单独一张表：记忆正文只放摘要参与召回；图片完整描述、语音全文、
    视频时间轴放这里，按需读取（``media_memory_read`` 工具）。
    把全文塞进 user_memory.content 会撑大召回上下文，且无法按时间段查询。
    """

    __tablename__ = "memory_media_asset"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_memory_media_asset_id"),
        Index("memory_media_asset_owner_idx", "owner_account_id", "created_at"),
        Index("memory_media_asset_memory_idx", "memory_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=True)
    owner_type = Column(
        String(16), nullable=False, server_default=text("'user'::character varying")
    )
    owner_admin_user_id = Column(UUID, ForeignKey("admin_user.id"), nullable=True)
    # SET NULL：Agent 注销后记忆/资产保留可追溯（2026-11-30 修「Agent 删不掉变僵尸」）
    owner_agent_id = Column(
        UUID, ForeignKey("admin_agent.id", ondelete="SET NULL"), nullable=True
    )
    # 关联的记忆行（写入完成后回填；记忆被删时置空，资产保留可追溯）
    memory_id = Column(UUID, ForeignKey("user_memory.id", ondelete="SET NULL"), nullable=True)
    # image / audio / video
    kind = Column(String(16), nullable=False, server_default=text("'image'::character varying"))
    url = Column(Text, nullable=False, server_default=text("''::text"))
    duration_sec = Column(Float, nullable=True)
    # 核心要点（进记忆正文，浅检索命中）
    summary = Column(Text, nullable=False, server_default=text("''::text"))
    # 图片完整文字描绘 / 音视频概览
    detail_text = Column(Text, nullable=False, server_default=text("''::text"))
    # 音频全文转写（视频为音轨全文）
    transcript = Column(Text, nullable=False, server_default=text("''::text"))
    # 视频/音频时间轴：[{start,end,caption,transcript}]
    timeline = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
