"""知识库标签服务。

复用既有 Tag 模型，仅管理知识库（板块）与素材（文档）两级的关联，
对齐 TagService 的 AppTag / WorkflowTag 写法。
"""
import json
import logging
import re
from dataclasses import dataclass
from uuid import UUID

from injector import inject
from sqlalchemy import func

from internal.exception import FailException
from internal.model import (
    KnowledgeBaseTag,
    KnowledgeDocument,
    KnowledgeDocumentTag,
    KnowledgeSegment,
    Tag,
)

logger = logging.getLogger(__name__)
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService


@inject
@dataclass
class KnowledgeTagService(BaseService):
    """知识库标签服务"""

    db: SQLAlchemy

    def get_owned_active_tag(self, account_id: UUID, tag_id: UUID) -> Tag | None:
        """取当前账号名下的启用标签；不存在或不属于该账号返回 None。"""
        return (
            self.db.session.query(Tag)
            .filter(
                Tag.id == tag_id,
                Tag.account_id == account_id,
                Tag.status == "active",
            )
            .one_or_none()
        )

    def attach_base_tag(self, account_id: UUID, knowledge_base_id: UUID, tag_id: UUID) -> KnowledgeBaseTag:
        """为板块打标签（幂等）。"""
        existing = (
            self.db.session.query(KnowledgeBaseTag)
            .filter_by(knowledge_base_id=knowledge_base_id, tag_id=tag_id)
            .one_or_none()
        )
        if existing is not None:
            return existing
        return self.create(
            KnowledgeBaseTag,
            account_id=account_id,
            knowledge_base_id=knowledge_base_id,
            tag_id=tag_id,
        )

    def detach_base_tag(self, knowledge_base_id: UUID, tag_id: UUID) -> bool:
        """移除板块标签，返回是否确有移除。"""
        link = (
            self.db.session.query(KnowledgeBaseTag)
            .filter_by(knowledge_base_id=knowledge_base_id, tag_id=tag_id)
            .one_or_none()
        )
        if link is None:
            return False
        self.delete(link)
        return True

    def list_base_tags(self, knowledge_base_id: UUID) -> list[Tag]:
        """列出某板块的全部标签。"""
        rows = (
            self.db.session.query(KnowledgeBaseTag)
            .filter_by(knowledge_base_id=knowledge_base_id)
            .all()
        )
        tag_ids = [row.tag_id for row in rows]
        if not tag_ids:
            return []
        return self.db.session.query(Tag).filter(Tag.id.in_(tag_ids)).all()

    def attach_document_tag(
        self,
        account_id: UUID,
        knowledge_document_id: UUID,
        tag_id: UUID,
        verify_document: bool = False,
    ) -> KnowledgeDocumentTag:
        """为素材打标签（幂等）；verify_document=True 时先确认素材存在。"""
        if verify_document:
            exists = (
                self.db.session.query(KnowledgeDocument)
                .filter_by(id=knowledge_document_id)
                .one_or_none()
            )
            if exists is None:
                raise FailException("素材不存在，无法打标签")

        existing = (
            self.db.session.query(KnowledgeDocumentTag)
            .filter_by(knowledge_document_id=knowledge_document_id, tag_id=tag_id)
            .one_or_none()
        )
        if existing is not None:
            return existing
        return self.create(
            KnowledgeDocumentTag,
            account_id=account_id,
            knowledge_document_id=knowledge_document_id,
            tag_id=tag_id,
        )

    def detach_document_tag(self, knowledge_document_id: UUID, tag_id: UUID) -> bool:
        """移除素材标签，返回是否确有移除。"""
        link = (
            self.db.session.query(KnowledgeDocumentTag)
            .filter_by(knowledge_document_id=knowledge_document_id, tag_id=tag_id)
            .one_or_none()
        )
        if link is None:
            return False
        self.delete(link)
        return True

    def list_document_tags(self, knowledge_document_id: UUID) -> list[Tag]:
        """列出某素材的全部标签。"""
        rows = (
            self.db.session.query(KnowledgeDocumentTag)
            .filter_by(knowledge_document_id=knowledge_document_id)
            .all()
        )
        tag_ids = [row.tag_id for row in rows]
        if not tag_ids:
            return []
        return self.db.session.query(Tag).filter(Tag.id.in_(tag_ids)).all()

    def resolve_tag_ids_by_names(self, names: list[str]) -> list[UUID]:
        """把标签名解析为标签 id（供检索工具按名过滤）。

        名称不存在时忽略该名称——若全部解析不到，调用方会拿到空列表并 fail closed。
        """
        normalized = [name.strip() for name in names if name and name.strip()]
        if not normalized:
            return []
        tags = self.db.session.query(Tag).filter(Tag.name.in_(normalized)).all()
        return [tag.id for tag in tags]

    def document_ids_for_tags(self, tag_ids: list[UUID], match_all: bool = False) -> list[UUID]:
        """按标签查素材 id 列表。

        match_all=True 取交集（须同时具备全部标签），False 取并集。
        用分组计数实现交集，避免多次子查询。
        """
        if not tag_ids:
            return []

        rows = (
            self.db.session.query(
                KnowledgeDocumentTag.knowledge_document_id,
                func.count(KnowledgeDocumentTag.tag_id).label("matched"),
            )
            .filter(KnowledgeDocumentTag.tag_id.in_(tag_ids))
            .group_by(KnowledgeDocumentTag.knowledge_document_id)
            .all()
        )
        if not match_all:
            return [row[0] for row in rows]
        required = len(set(tag_ids))
        return [row[0] for row in rows if int(row[1]) >= required]

    def list_account_tags(self, account_id: UUID) -> list[Tag]:
        """列出当前账号可用的自定义标签（供素材打标选择器）。"""
        return (
            self.db.session.query(Tag)
            .filter(Tag.account_id == account_id, Tag.status == "active")
            .order_by(Tag.created_at.desc())
            .all()
        )

    def create_account_tag(self, account_id: UUID, name: str) -> Tag:
        """创建账号自定义标签（同名幂等返回既有标签）。"""
        normalized = str(name or "").strip()
        if not normalized:
            raise FailException("标签名称不能为空")
        if len(normalized) > 50:
            raise FailException("标签名称不能超过50个字符")
        existing = (
            self.db.session.query(Tag)
            .filter(Tag.account_id == account_id, Tag.name == normalized)
            .one_or_none()
        )
        if existing is not None:
            return existing
        return self.create(
            Tag,
            account_id=account_id,
            name=normalized,
            tag_type="custom",
            status="active",
        )

    def suggest_document_tags(
        self,
        document_id: UUID,
        account_id: UUID,
        *,
        max_tags: int = 3,
    ) -> list[Tag]:
        """根据素材名称/内容摘要，从当前账号已有标签中推荐最相关的标签。

        只做建议不写库（由路由/用户确认后再 attach）；模型不可用、提示词未就绪或
        响应无法解析时抛出 FailException 给调用方可读提示。
        """
        document = self.db.session.query(KnowledgeDocument).filter_by(id=document_id).one_or_none()
        if document is None:
            return []
        candidate_tags = self.list_account_tags(account_id)
        if not candidate_tags:
            return []
        segments = (
            self.db.session.query(KnowledgeSegment)
            .filter(KnowledgeSegment.knowledge_document_id == document_id)
            .order_by(KnowledgeSegment.position.asc())
            .limit(3)
            .all()
        )
        content_preview = "\n".join(
            str(getattr(segment, "content", "") or "").strip()
            for segment in segments
            if str(getattr(segment, "content", "") or "").strip()
        )[:1500]
        try:
            from internal.service.language_model_service import LanguageModelService
            from internal.service.prompt_sync_service import PromptSyncService

            prompt = PromptSyncService.get_prompt(
                "knowledge_auto_tag_prompt",
                name=str(getattr(document, "name", "") or ""),
                content=content_preview or "（暂无解析文本）",
                tags=", ".join(str(tag.name or "") for tag in candidate_tags),
            )
            if not prompt:
                raise FailException("自动打标提示词未就绪，请稍后重试")
            model = LanguageModelService.get_feature_model("tag_assignment")
            response = model.invoke(prompt)
        except FailException:
            raise
        except Exception as exc:
            logger.warning("自动打标模型调用失败 document_id=%s", document_id, exc_info=True)
            raise FailException("自动打标暂不可用，请稍后重试") from exc
        raw = getattr(response, "content", response)
        if isinstance(raw, list):
            raw = "\n".join(
                str(part.get("text", "") if isinstance(part, dict) else part)
                for part in raw
            )
        names = self._parse_tag_suggestions(str(raw or ""))
        tag_by_name = {str(tag.name or "").strip().lower(): tag for tag in candidate_tags}
        result: list[Tag] = []
        seen: set[str] = set()
        for name in names:
            normalized = name.strip().lower()
            if not normalized or normalized in seen:
                continue
            tag = tag_by_name.get(normalized)
            if tag is None:
                continue
            seen.add(normalized)
            result.append(tag)
            if len(result) >= max_tags:
                break
        return result

    @staticmethod
    def _parse_tag_suggestions(text: str) -> list[str]:
        """解析模型返回：优先 JSON 字符串数组，其次按逗号/顿号/换行分隔。"""
        cleaned = str(text or "").strip()
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        except Exception:
            pass
        parts = re.split(r"[,\n，、;；]+", cleaned)
        return [part.strip().strip("\"'“”「」[]") for part in parts if part.strip()]
