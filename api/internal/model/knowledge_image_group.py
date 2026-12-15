"""知识库图片组（多图关联）：把同产品/同场景/同故事板的多张图片素材归为一组。

与分区/标签的区别：分区是互斥层级、标签是可交叉属性；图片组表达「素材集合」语义
（一组图作为一个整体被浏览/检索/引用），组内可排序、可标注 caption、可指定封面。
"""
from datetime import UTC, datetime

from sqlalchemy import (
    UUID,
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

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class KnowledgeImageGroup(Base):
    __tablename__ = "knowledge_image_group"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_knowledge_image_group_id"),
        Index("knowledge_image_group_kb_idx", "knowledge_base_id"),
        Index("knowledge_image_group_account_idx", "account_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(UUID, ForeignKey("account.id"), nullable=False)
    knowledge_base_id = Column(
        UUID, ForeignKey("knowledge_base.id", ondelete="CASCADE"), nullable=False
    )
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    description = Column(Text, nullable=False, server_default=text("''::text"))
    cover_document_id = Column(UUID, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )


class KnowledgeImageGroupItem(Base):
    __tablename__ = "knowledge_image_group_item"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_knowledge_image_group_item_id"),
        UniqueConstraint(
            "group_id", "knowledge_document_id", name="uq_knowledge_image_group_item_pair"
        ),
        Index("knowledge_image_group_item_group_idx", "group_id"),
        Index("knowledge_image_group_item_doc_idx", "knowledge_document_id"),
        Index("knowledge_image_group_item_kb_idx", "knowledge_base_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    group_id = Column(
        UUID,
        ForeignKey("knowledge_image_group.id", ondelete="CASCADE"),
        nullable=False,
    )
    knowledge_base_id = Column(
        UUID, ForeignKey("knowledge_base.id", ondelete="CASCADE"), nullable=False
    )
    account_id = Column(UUID, ForeignKey("account.id"), nullable=False)
    knowledge_document_id = Column(
        UUID, ForeignKey("knowledge_document.id", ondelete="CASCADE"), nullable=False
    )
    sort_order = Column(Integer, nullable=False, server_default=text("1"))
    caption = Column(Text, nullable=False, server_default=text("''::text"))
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
