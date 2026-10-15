from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from internal.extension.database_extension import db
from internal.lib.helper import utc_now_naive


class VideoDraft(db.Model):
    """出片草稿：可编辑的成片编辑计划（video_finish 的 plan 持久化版）。

    **为什么需要**（用户需求 2026-10-15）：一键成片后预览的应是**草稿**而非成片——
    用户可以手动调整，或让小钰精调微调；出片因此工具化/碎片化（创建/查看/编辑/渲染），
    每一步有迹可循。

    与渲染链的关系：``plan`` 直接使用 ``normalize_plan`` 的 schema（唯一权威，每次编辑
    后重新校验）；渲染走 ``VideoEditService.render_finish_plan``（与 video_finish 工具
    同一实现）。草稿**引用**素材文档（plan 内 document_id），不复制文件。
    """

    __tablename__ = "video_draft"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_video_draft_id"),
        Index("video_draft_owner_status_idx", "owner_account_id", "status"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    owner_account_id = Column(UUID, ForeignKey("account.id"), nullable=False)
    title = Column(String(255), nullable=False, server_default=text("''::character varying"))
    # 编辑计划（normalize_plan 归一后的产物形状；编辑必须再过一次 normalize_plan）
    plan = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # 每次编辑 +1（与 video_draft_revision.version 对齐；当前版本 = 最新 revision）
    version = Column(Integer, nullable=False, server_default=text("1"))
    # draft（可编辑）/ rendering（渲染中）/ rendered（已出片）/ failed（渲染失败，原因见 last_error）
    status = Column(
        String(32), nullable=False, server_default=text("'draft'::character varying")
    )
    # 最近一次渲染产物（成品库文档；本地库时文件在用户电脑上）
    rendered_document_id = Column(UUID, ForeignKey("knowledge_document.id"), nullable=True)
    rendered_local_path = Column(Text, nullable=False, server_default=text("''::text"))
    last_error = Column(Text, nullable=False, server_default=text("''::text"))
    # 「有迹可循」：草稿从哪次对话/消息产生
    source_conversation_id = Column(UUID, nullable=True)
    source_message_id = Column(UUID, nullable=True)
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


class VideoDraftRevision(db.Model):
    """出片草稿版本快照（每次编辑/回滚生成一条；仅追加，永不删除）。"""

    __tablename__ = "video_draft_revision"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_video_draft_revision_id"),
        UniqueConstraint("draft_id", "version", name="uq_video_draft_revision_draft_version"),
        Index("video_draft_revision_draft_version_idx", "draft_id", "version"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    draft_id = Column(UUID, ForeignKey("video_draft.id", ondelete="CASCADE"), nullable=False)
    version = Column(Integer, nullable=False)
    plan = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # 人话摘要（如「第 2 段 out_sec: 8.2 → 5.0」）；展示与小钰复述用
    change_summary = Column(
        String(500), nullable=False, server_default=text("''::character varying")
    )
    # agent（小钰编辑）/ user（工作台手动编辑）/ system（回滚等系统动作）
    edited_by = Column(
        String(16), nullable=False, server_default=text("'agent'::character varying")
    )
    created_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"), default=utc_now_naive
    )
