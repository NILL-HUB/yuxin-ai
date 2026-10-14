from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from internal.extension.database_extension import db
from internal.lib.helper import utc_now_naive


class PlatformDraft(db.Model):
    """平台发布草稿（成片 → 待发布内容）。

    **为什么需要**：用户要求「完整未发布成品在桌面客户端处理完之后默认存到用户的本地，
    以草稿形式存在；用户可以自由预览和重新让小钰改进；没问题之后通过审批弹窗发布」。

    与 `knowledge_document` 的关系：草稿**引用**产物文档（通常是本地库里的成片，
    文件只在用户电脑上），草稿本身只存"发布要用的内容"（标题/正文/话题/封面）
    与状态机，不复制文件。
    """

    __tablename__ = "platform_draft"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_platform_draft_id"),
        Index("platform_draft_owner_status_idx", "owner_account_id", "status"),
        Index("platform_draft_platform_idx", "platform"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=False)
    # 目标平台：xhs / douyin（与 platform_session.platform 同口径）
    platform = Column(String(32), nullable=False, server_default=text("'xhs'::character varying"))
    # 产物文档（成品库里的成片；本地库时文件在用户电脑上）
    document_id = Column(UUID, ForeignKey("knowledge_document.id"), nullable=True)
    # 本机路径（本地库产物）：发布时桌面端直接用它上传，无需下载
    local_path = Column(Text, nullable=False, server_default=text("''::text"))
    device_id = Column(String(128), nullable=False, server_default=text("''::character varying"))
    title = Column(String(255), nullable=False, server_default=text("''::character varying"))
    caption = Column(Text, nullable=False, server_default=text("''::text"))
    # 话题标签（不带 # 的裸词数组）
    topics = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # 封面文档（可选，来自素材库）
    cover_document_id = Column(UUID, ForeignKey("knowledge_document.id"), nullable=True)
    # draft（待发布）/ published（已发布）/ failed（发布失败，原因见 last_error）
    status = Column(String(32), nullable=False, server_default=text("'draft'::character varying"))
    published_url = Column(Text, nullable=False, server_default=text("''::text"))
    last_error = Column(Text, nullable=False, server_default=text("''::text"))
    published_at = Column(DateTime, nullable=True)
    created_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), default=utc_now_naive
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=utc_now_naive,
    )
