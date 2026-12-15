"""知识库图片组服务（多图关联）。

职责：把同一知识库内的多张图片素材组织成「图片组」（可命名/描述/排序/封面），
供用户按组浏览/筛选，也供 Agent 按 image_group_id 限定检索范围。
与分区（互斥分类）、标签（交叉属性）不同，图片组表达素材集合语义，一张图可属于多个组。
"""
from dataclasses import dataclass
from uuid import UUID

from injector import inject
from sqlalchemy import func

from internal.entity.knowledge_entity import DocumentMediaType
from internal.exception import NotFoundException, ValidateErrorException
from internal.model import (
    KnowledgeDocument,
    KnowledgeImageGroup,
    KnowledgeImageGroupItem,
)
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService


@inject
@dataclass
class KnowledgeImageGroupService(BaseService):
    db: SQLAlchemy

    @staticmethod
    def _normalize_name(name) -> str:
        normalized = str(name or "").strip()
        if not normalized:
            raise ValidateErrorException("图片组名称不能为空")
        if len(normalized) > 100:
            raise ValidateErrorException("图片组名称不能超过100个字符")
        return normalized

    def _get_group(
        self, knowledge_base_id, group_id, account_id
    ) -> KnowledgeImageGroup:
        group = (
            self.db.session.query(KnowledgeImageGroup)
            .filter_by(
                id=group_id,
                knowledge_base_id=knowledge_base_id,
                account_id=account_id,
            )
            .one_or_none()
        )
        if group is None:
            raise NotFoundException("图片组不存在，请核实后重试")
        return group

    def _get_owned_document(
        self, knowledge_base_id, document_id, account_id
    ) -> KnowledgeDocument:
        document = (
            self.db.session.query(KnowledgeDocument)
            .filter_by(
                id=document_id,
                knowledge_base_id=knowledge_base_id,
                owner_account_id=account_id,
            )
            .one_or_none()
        )
        if document is None:
            raise NotFoundException("图片素材不存在，请核实后重试")
        return document

    def _attach_item_counts(self, groups: list[KnowledgeImageGroup]) -> None:
        if not groups:
            return
        group_ids = [group.id for group in groups]
        try:
            rows = (
                self.db.session.query(
                    KnowledgeImageGroupItem.group_id,
                    func.count(KnowledgeImageGroupItem.id),
                )
                .filter(KnowledgeImageGroupItem.group_id.in_(group_ids))
                .group_by(KnowledgeImageGroupItem.group_id)
                .all()
            )
            counts = {str(row[0]): int(row[1] or 0) for row in rows}
        except Exception:
            counts = {}
        for group in groups:
            setattr(group, "item_count", counts.get(str(group.id), 0))

    def list_groups(
        self, knowledge_base_id, account_id
    ) -> list[KnowledgeImageGroup]:
        groups = (
            self.db.session.query(KnowledgeImageGroup)
            .filter_by(
                knowledge_base_id=knowledge_base_id,
                account_id=account_id,
            )
            .order_by(KnowledgeImageGroup.created_at.desc())
            .all()
        )
        self._attach_item_counts(groups)
        return groups

    def get_group(self, knowledge_base_id, group_id, account_id) -> KnowledgeImageGroup:
        group = self._get_group(knowledge_base_id, group_id, account_id)
        self._attach_item_counts([group])
        return group

    def create_group(
        self,
        knowledge_base_id,
        account_id,
        name,
        description: str = "",
        document_ids: list | None = None,
    ) -> KnowledgeImageGroup:
        normalized_name = self._normalize_name(name)
        duplicated = (
            self.db.session.query(KnowledgeImageGroup)
            .filter_by(
                knowledge_base_id=knowledge_base_id,
                account_id=account_id,
                name=normalized_name,
            )
            .one_or_none()
        )
        if duplicated is not None:
            raise ValidateErrorException("该知识库下已存在同名图片组")
        group = self.create(
            KnowledgeImageGroup,
            account_id=account_id,
            knowledge_base_id=knowledge_base_id,
            name=normalized_name,
            description=str(description or "").strip()[:2000],
            cover_document_id=None,
        )
        for raw_doc_id in document_ids or []:
            try:
                doc_uuid = UUID(str(raw_doc_id))
            except (TypeError, ValueError):
                raise ValidateErrorException("图片素材标识非法")
            self.add_item(
                knowledge_base_id,
                group.id,
                account_id,
                doc_uuid,
            )
        self._attach_item_counts([group])
        return group

    def update_group(
        self,
        knowledge_base_id,
        group_id,
        account_id,
        *,
        name: str | None = None,
        description: str | None = None,
        cover_document_id=None,
    ) -> KnowledgeImageGroup:
        group = self._get_group(knowledge_base_id, group_id, account_id)
        update_fields: dict = {}
        if name is not None:
            normalized_name = self._normalize_name(name)
            duplicated = (
                self.db.session.query(KnowledgeImageGroup)
                .filter_by(
                    knowledge_base_id=knowledge_base_id,
                    account_id=account_id,
                    name=normalized_name,
                )
                .filter(KnowledgeImageGroup.id != group.id)
                .one_or_none()
            )
            if duplicated is not None:
                raise ValidateErrorException("该知识库下已存在同名图片组")
            update_fields["name"] = normalized_name
        if description is not None:
            update_fields["description"] = str(description).strip()[:2000]
        if cover_document_id is not None:
            raw_cover = str(cover_document_id).strip()
            if not raw_cover:
                update_fields["cover_document_id"] = None
            else:
                try:
                    cover_uuid = UUID(raw_cover)
                except (TypeError, ValueError):
                    raise ValidateErrorException("封面素材标识非法")
                exists = (
                    self.db.session.query(KnowledgeImageGroupItem)
                    .filter_by(
                        group_id=group.id,
                        knowledge_document_id=cover_uuid,
                    )
                    .one_or_none()
                )
                if exists is None:
                    raise ValidateErrorException("封面素材必须属于该图片组")
                update_fields["cover_document_id"] = cover_uuid
        if update_fields:
            self.update(group, **update_fields)
        return group

    def delete_group(self, knowledge_base_id, group_id, account_id) -> bool:
        group = self._get_group(knowledge_base_id, group_id, account_id)
        items = (
            self.db.session.query(KnowledgeImageGroupItem)
            .filter_by(group_id=group.id)
            .all()
        )
        for item in items:
            self.delete(item)
        self.delete(group)
        return True

    def list_group_items(
        self, knowledge_base_id, group_id, account_id
    ) -> list[dict]:
        group = self._get_group(knowledge_base_id, group_id, account_id)
        items = (
            self.db.session.query(KnowledgeImageGroupItem)
            .filter_by(group_id=group.id)
            .order_by(
                KnowledgeImageGroupItem.sort_order.asc(),
                KnowledgeImageGroupItem.created_at.asc(),
            )
            .all()
        )
        doc_ids = [item.knowledge_document_id for item in items]
        docs: dict[str, KnowledgeDocument] = {}
        if doc_ids:
            rows = (
                self.db.session.query(KnowledgeDocument)
                .filter(KnowledgeDocument.id.in_(doc_ids))
                .all()
            )
            docs = {str(row.id): row for row in rows}
        result: list[dict] = []
        for item in items:
            document = docs.get(str(item.knowledge_document_id))
            if document is None:
                continue
            result.append(
                {
                    "item_id": str(item.id),
                    "document_id": str(item.knowledge_document_id),
                    "name": str(getattr(document, "name", "") or ""),
                    "caption": str(getattr(item, "caption", "") or ""),
                    "sort_order": int(getattr(item, "sort_order", 0) or 0),
                    "is_cover": str(group.cover_document_id or "")
                    == str(item.knowledge_document_id),
                    "media_type": str(getattr(document, "media_type", "") or "image"),
                }
            )
        return result

    def add_item(
        self,
        knowledge_base_id,
        group_id,
        account_id,
        document_id,
        *,
        caption: str = "",
        sort_order: int | None = None,
    ) -> KnowledgeImageGroupItem:
        group = self._get_group(knowledge_base_id, group_id, account_id)
        document = self._get_owned_document(
            knowledge_base_id, document_id, account_id
        )
        if str(getattr(document, "media_type", "") or "") != DocumentMediaType.IMAGE.value:
            raise ValidateErrorException("只能将图片素材加入图片组")
        existing = (
            self.db.session.query(KnowledgeImageGroupItem)
            .filter_by(
                group_id=group.id,
                knowledge_document_id=document.id,
            )
            .one_or_none()
        )
        if existing is not None:
            if caption:
                self.update(existing, caption=str(caption).strip()[:1000])
            return existing
        if sort_order is None:
            max_order = (
                self.db.session.query(
                    func.coalesce(func.max(KnowledgeImageGroupItem.sort_order), 0)
                )
                .filter(KnowledgeImageGroupItem.group_id == group.id)
                .scalar()
                or 0
            )
            sort_order = int(max_order) + 1
        return self.create(
            KnowledgeImageGroupItem,
            group_id=group.id,
            knowledge_base_id=knowledge_base_id,
            account_id=account_id,
            knowledge_document_id=document.id,
            sort_order=int(sort_order),
            caption=str(caption or "").strip()[:1000],
        )

    def remove_item(
        self, knowledge_base_id, group_id, account_id, document_id
    ) -> bool:
        group = self._get_group(knowledge_base_id, group_id, account_id)
        item = (
            self.db.session.query(KnowledgeImageGroupItem)
            .filter_by(
                group_id=group.id,
                knowledge_document_id=document_id,
            )
            .one_or_none()
        )
        if item is None:
            return False
        self.delete(item)
        if str(group.cover_document_id or "") == str(document_id):
            self.update(group, cover_document_id=None)
        return True

    def list_document_groups(
        self, knowledge_base_id, document_id, account_id
    ) -> list[KnowledgeImageGroup]:
        rows = (
            self.db.session.query(KnowledgeImageGroupItem.group_id)
            .filter_by(
                knowledge_base_id=knowledge_base_id,
                knowledge_document_id=document_id,
                account_id=account_id,
            )
            .all()
        )
        group_ids = [row[0] for row in rows]
        if not group_ids:
            return []
        groups = (
            self.db.session.query(KnowledgeImageGroup)
            .filter(
                KnowledgeImageGroup.id.in_(group_ids),
                KnowledgeImageGroup.account_id == account_id,
            )
            .order_by(KnowledgeImageGroup.created_at.desc())
            .all()
        )
        self._attach_item_counts(groups)
        return groups
