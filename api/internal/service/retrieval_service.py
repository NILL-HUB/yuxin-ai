import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from injector import inject
from langchain_core.documents import Document as LCDocument
from sqlalchemy import func
from langchain_core.tools import BaseTool, tool
from internal.entity.dataset_entity import DocumentStatus, RetrievalStrategy
from internal.entity.knowledge_entity import DocumentMediaType, KnowledgeScope
from internal.model import KnowledgeBase, KnowledgeSegment
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .jieba_service import JiebaService
from pydantic import BaseModel, Field
from .knowledge_tag_service import KnowledgeTagService
from .knowledge_vector_service import KnowledgeVectorService
from .rerank_service import RerankService
from .visual_embedding_service import VisualEmbeddingService
from internal.core.agent.entities.tool_policy_entity import KNOWLEDGE_RETRIEVAL_TOOL_NAME
from internal.lib.runtime_context import app_session_scope

logger = logging.getLogger(__name__)


# 分层检索的作用域优先级顺序：用户个人 → 项目 → 租户 → 系统
# 对应架构文档 11.4 的分层检索要求
_LAYERED_SCOPE_ORDER: list[str] = [
    KnowledgeScope.USER_MEMORY.value,
    KnowledgeScope.USER_CONTENT.value,
    KnowledgeScope.PROJECT.value,
    KnowledgeScope.TENANT.value,
    KnowledgeScope.SYSTEM.value,
]


@dataclass
class SearchResult:
    """分层检索结果数据结构，保留来源作用域信息（架构文档 11.4 第 4 点）"""
    content: str
    score: float
    knowledge_base_id: str
    knowledge_scope: str
    document_id: str = ""
    segment_id: str = ""
    # 透传的额外元数据，便于上游消费
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "content": self.content,
            "score": self.score,
            "knowledge_base_id": self.knowledge_base_id,
            "knowledge_scope": self.knowledge_scope,
            "document_id": self.document_id,
            "segment_id": self.segment_id,
            "metadata": self.metadata,
        }


@dataclass
class RetrievalFilter:
    """检索过滤条件（结构化）。

    标签会在服务层解析为 document_ids 后与结构化条件合并下推；
    分区/媒体类型同样先解析出受限素材 id，保证**所有检索分支**受同一约束，
    避免某一分支绕过过滤。
    """

    partition_id: UUID | None = None
    media_types: list[str] | None = None
    tag_ids: list[UUID] | None = None
    match_all_tags: bool = False
    score_threshold: float | None = None
    # 精确检索增强：限定单个素材、时间范围（视频/音频片段的 start/end 秒）
    document_id: UUID | None = None
    time_start: float | None = None
    time_end: float | None = None
    # 多图关联：限定在某个图片组内的图片素材
    image_group_id: UUID | None = None

    def structured_only(self) -> bool:
        """是否只含可直接下推的结构化条件（不含标签）。"""
        return not self.tag_ids


@inject
@dataclass
class RetrievalService(BaseService):
    """检索服务"""
    db: SQLAlchemy
    jieba_service: JiebaService
    knowledge_vector_service: KnowledgeVectorService
    rerank_service: RerankService = None
    # 标签过滤依赖；必须用具体类型标注（injector 不支持 Any 注入）
    knowledge_tag_service: KnowledgeTagService = None
    # 视觉向量召回（补充通道）；同样必须是具体类型
    visual_embedding_service: VisualEmbeddingService = None

    def _resolve_tag_document_ids(self, retrieval_filter: RetrievalFilter) -> list[UUID] | None:
        """解析标签过滤对应的素材 id。

        必须用 `is None` 而非真假值判断：`tag_ids == []` 表示「有标签过滤但一个都没匹配上」，
        属于 fail closed 情形；若写成 `if not tag_ids` 会让空列表退化成「无标签过滤」，
        静默召回全库——这是最危险的失效模式。

        Returns:
            None 表示未使用标签过滤；[] 表示无任何素材命中（调用方须直接返回空）。
        """
        if retrieval_filter.tag_ids is None:
            return None
        service = getattr(self, "knowledge_tag_service", None)
        if service is None:
            return []
        return list(
            service.document_ids_for_tags(
                retrieval_filter.tag_ids, match_all=retrieval_filter.match_all_tags
            )
        )

    def _resolve_structural_document_ids(self, retrieval_filter: RetrievalFilter) -> list[UUID] | None:
        """把分区/媒体类型过滤解析为素材 id，供全文分支使用。

        向量分支无需此步（分区与媒体类型已下推进向量 SQL，命中 HNSW 索引），
        但全文检索作用于 knowledge_segment，必须显式限定素材范围。

        Returns:
            None 表示无结构化过滤；[] 表示无素材命中（调用方须直接返回空）。
        """
        if (
            retrieval_filter.partition_id is None
            and not retrieval_filter.media_types
            and retrieval_filter.document_id is None
            and retrieval_filter.image_group_id is None
        ):
            return None

        from internal.model import KnowledgeDocument

        query = self.db.session.query(KnowledgeDocument).filter(
            KnowledgeDocument.status == DocumentStatus.COMPLETED.value,
        )
        if retrieval_filter.partition_id is not None:
            query = query.filter(KnowledgeDocument.partition_id == retrieval_filter.partition_id)
        if retrieval_filter.media_types:
            query = query.filter(KnowledgeDocument.media_type.in_(retrieval_filter.media_types))
        if retrieval_filter.document_id is not None:
            query = query.filter(KnowledgeDocument.id == retrieval_filter.document_id)
        if retrieval_filter.image_group_id is not None:
            from internal.model import KnowledgeImageGroupItem

            group_doc_ids = self.db.session.query(
                KnowledgeImageGroupItem.knowledge_document_id
            ).filter(KnowledgeImageGroupItem.group_id == retrieval_filter.image_group_id)
            query = query.filter(KnowledgeDocument.id.in_(group_doc_ids))
        return [row.id for row in query.all()]

    def _restricted_document_ids_for_full_text(
        self, retrieval_filter: RetrievalFilter, tag_document_ids: list[UUID] | None
    ) -> list[UUID] | None:
        """为全文分支求「标签 ∩ 结构化」的受限素材范围。

        Returns:
            None 表示全文分支不受限；[] 表示无命中（调用方须直接返回空）。
        """
        structural = self._resolve_structural_document_ids(retrieval_filter)
        if structural == []:
            return []
        if tag_document_ids is None:
            return structural
        if structural is None:
            return tag_document_ids
        overlap = set(tag_document_ids) & set(structural)
        return list(overlap)

    def search_in_knowledge_base(
            self,
            knowledge_base_ids: list[UUID],
            query: str,
            account_id: UUID,
            k: int = 4,
            retrieval_strategy: str = RetrievalStrategy.HYBRID.value,
            knowledge_scope: str | None = None,
            retrieval_filter: RetrievalFilter | None = None,
            _allow_query_expansion: bool = True,
    ) -> list[LCDocument]:
        """在新版知识库（KnowledgeBase/KnowledgeSegment）中执行 RAG 检索，返回 LangChain 文档列表

        retrieval_filter 的分区/媒体类型直接下推进向量 SQL；标签与全文分支所需的
        素材范围在服务层解析。**所有分支共享同一过滤语义**，任一分支都不得绕过。
        """
        knowledge_bases = self.db.session.query(KnowledgeBase).filter(
            KnowledgeBase.id.in_(knowledge_base_ids),
            KnowledgeBase.enabled.is_(True),
        ).all()
        if not knowledge_bases:
            return []

        vector_kwargs: dict = {}
        restricted_document_ids: list[UUID] | None = None
        # 标签收敛出的素材范围：视觉补充召回必须复用同一范围，否则等于绕过标签过滤
        tag_document_ids: list[UUID] | None = None
        visual_scope_ids: list[UUID] | None = None
        # 有素材/时间范围限定时扩大候选，避免先截断 k 再过滤导致结果不足
        has_time_filter = bool(
            retrieval_filter is not None
            and (retrieval_filter.time_start is not None or retrieval_filter.time_end is not None)
        )
        fetch_k = max(int(k) * 3, 24) if has_time_filter else int(k)
        if retrieval_filter is not None:
            tag_document_ids = self._resolve_tag_document_ids(retrieval_filter)
            # 标签无命中：直接返回空，**不得**退化为不过滤
            if tag_document_ids == []:
                return []

            if retrieval_filter.partition_id is not None:
                vector_kwargs["partition_id"] = retrieval_filter.partition_id
            if retrieval_filter.media_types:
                vector_kwargs["media_types"] = list(retrieval_filter.media_types)
            if retrieval_filter.score_threshold is not None:
                vector_kwargs["score_threshold"] = float(retrieval_filter.score_threshold)
            vector_doc_ids: list[UUID] | None = tag_document_ids
            if retrieval_filter.document_id is not None:
                if vector_doc_ids is None:
                    vector_doc_ids = [retrieval_filter.document_id]
                else:
                    vector_doc_ids = [d for d in vector_doc_ids if d == retrieval_filter.document_id]
                    if not vector_doc_ids:
                        return []
            if retrieval_filter.image_group_id is not None:
                group_doc_ids = self._resolve_image_group_document_ids(
                    retrieval_filter.image_group_id
                )
                if not group_doc_ids:
                    return []
                if vector_doc_ids is None:
                    vector_doc_ids = group_doc_ids
                else:
                    group_set = set(group_doc_ids)
                    vector_doc_ids = [d for d in vector_doc_ids if d in group_set]
                    if not vector_doc_ids:
                        return []
            if vector_doc_ids:
                vector_kwargs["document_ids"] = vector_doc_ids
            visual_scope_ids = vector_doc_ids

            if retrieval_strategy != RetrievalStrategy.SEMANTIC.value:
                restricted_document_ids = self._restricted_document_ids_for_full_text(
                    retrieval_filter, tag_document_ids
                )
                if restricted_document_ids == []:
                    return []
                self._last_restricted_document_ids = restricted_document_ids

        enabled_kb_ids = [kb.id for kb in knowledge_bases]
        if retrieval_strategy == RetrievalStrategy.SEMANTIC.value:
            documents = self._semantic_search_knowledge_base(
                knowledge_bases, query, fetch_k, knowledge_scope=knowledge_scope, **vector_kwargs
            )
        elif retrieval_strategy == RetrievalStrategy.FULL_TEXT.value:
            documents = self._full_text_search_knowledge_base(
                enabled_kb_ids, query, fetch_k, document_ids=restricted_document_ids
            )
        else:
            documents = self._hybrid_search_knowledge_base(
                knowledge_bases, enabled_kb_ids, query, fetch_k,
                knowledge_scope=knowledge_scope, account_id=account_id,
                restricted_document_ids=restricted_document_ids,
                vector_kwargs=vector_kwargs,
            )

        # 视觉向量补充召回：仅在语义/混合策略下并行补充（全文是关键词路径，不引入编码调用）
        if retrieval_strategy != RetrievalStrategy.FULL_TEXT.value:
            visual_documents = self._visual_recall_knowledge_base(
                knowledge_bases, query, fetch_k, retrieval_filter, visual_scope_ids,
            )
            documents = self._merge_visual_documents(documents, visual_documents, fetch_k)

        # 阈值过滤放在合并之后：视觉命中同样是带真实分数的语义结果，
        # 若只滤文本分支，低分帧会绕过用户设定的相似度下限。
        documents = self._apply_score_threshold(documents, retrieval_filter)
        # 从片段 metadata 补齐时间/帧等定位字段（向量/全文分支原始结果不带这些字段）
        documents = self._enrich_document_metadata(documents)
        # 时间范围过滤（视频/音频片段的 start_sec/end_sec 与查询窗口相交）
        documents = self._apply_time_range(documents, retrieval_filter)

        # 原始查询无命中时，按需做一次查询扩展（rewrite → HyDE）；任一增强命中即返回。
        # 扩展内部递归调用关闭扩展（_allow_query_expansion=False），避免循环与重复计费。
        if (
            not documents
            and _allow_query_expansion
            and self._should_expand_query(query, retrieval_strategy, retrieval_filter)
        ):
            expanded = self._search_with_query_expansion(
                knowledge_base_ids=knowledge_base_ids,
                query=query,
                account_id=account_id,
                k=k,
                retrieval_strategy=retrieval_strategy,
                knowledge_scope=knowledge_scope,
                retrieval_filter=retrieval_filter,
            )
            if expanded:
                return expanded

        segment_ids = [
            document.metadata.get("segment_id")
            for document in documents
            if document.metadata.get("segment_id")
        ]
        if segment_ids:
            with self.db.auto_commit():
                self.db.session.query(KnowledgeSegment).filter(
                    KnowledgeSegment.id.in_(segment_ids),
                ).update({
                    "hit_count": KnowledgeSegment.hit_count + 1,
                })

        return documents[:k]

    def _resolve_image_group_document_ids(self, image_group_id: UUID) -> list[UUID]:
        """解析图片组内素材 id（供向量/全文/视觉分支统一限制）。"""
        try:
            from internal.model import KnowledgeImageGroupItem

            rows = (
                self.db.session.query(KnowledgeImageGroupItem.knowledge_document_id)
                .filter(KnowledgeImageGroupItem.group_id == image_group_id)
                .all()
            )
            return [row[0] for row in rows]
        except Exception:
            logger.warning("解析图片组素材范围失败 group_id=%s", image_group_id, exc_info=True)
            return []

    def _should_expand_query(
            self,
            query: str,
            retrieval_strategy: str,
            retrieval_filter: RetrievalFilter | None,
    ) -> bool:
        """判断是否允许查询扩展：只对模糊自然语言语义检索启用。

        显式精确检索（编号 token / 指定素材 / 时间区间）不改写查询——改写会破坏
        编号与精确定位语义；纯全文/结构化查询也不走 LLM 扩展。
        """
        text = str(query or "").strip()
        if len(text) < 2:
            return False
        if retrieval_strategy == RetrievalStrategy.FULL_TEXT.value:
            return False
        if self._extract_code_tokens(text):
            return False
        if retrieval_filter is not None and (
            retrieval_filter.document_id is not None
            or retrieval_filter.time_start is not None
            or retrieval_filter.time_end is not None
        ):
            return False
        return True

    def _search_with_query_expansion(
            self,
            *,
            knowledge_base_ids: list[UUID],
            query: str,
            account_id: UUID,
            k: int,
            retrieval_strategy: str,
            knowledge_scope: str | None,
            retrieval_filter: RetrievalFilter | None,
    ) -> list[LCDocument]:
        """无命中增强：先 query rewrite，仍无命中再 HyDE；失败静默跳过。"""
        try:
            from internal.service.knowledge_query_rewriter import KnowledgeQueryRewriter

            rewriter = KnowledgeQueryRewriter()
            if not rewriter.available():
                return []
        except Exception:
            logger.debug("知识库查询扩展不可用，跳过", exc_info=True)
            return []

        def _run_expansion(label: str, expanded_query: str | None) -> list[LCDocument]:
            text = str(expanded_query or "").strip()
            if not text:
                return []
            results = self.search_in_knowledge_base(
                knowledge_base_ids=knowledge_base_ids,
                query=text,
                account_id=account_id,
                k=k,
                retrieval_strategy=retrieval_strategy,
                knowledge_scope=knowledge_scope,
                retrieval_filter=retrieval_filter,
                _allow_query_expansion=False,
            )
            if not results:
                return []
            for doc in results:
                meta = getattr(doc, "metadata", None)
                if not isinstance(meta, dict):
                    continue
                meta["query_expansion"] = label
                meta["expanded_query"] = text[:200]
            return results[:k]

        try:
            rewritten = rewriter.rewrite(query)
        except Exception:
            logger.debug("知识库查询改写失败，跳过", exc_info=True)
            rewritten = None
        results = _run_expansion("rewrite", rewritten)
        if results:
            return results

        try:
            hypothetical = rewriter.hyde(query)
        except Exception:
            logger.debug("知识库 HyDE 失败，跳过", exc_info=True)
            hypothetical = None
        return _run_expansion("hyde", hypothetical)

    def _enrich_document_metadata(self, documents: list[LCDocument]) -> list[LCDocument]:
        """把片段的定位元数据（时间/帧/媒体类型）合并进检索结果 metadata。"""
        if not documents:
            return documents
        segment_ids = []
        for doc in documents:
            sid = (getattr(doc, "metadata", None) or {}).get("segment_id")
            if sid:
                try:
                    segment_ids.append(UUID(str(sid)))
                except (TypeError, ValueError):
                    continue
        if not segment_ids:
            return documents
        try:
            rows = (
                self.db.session.query(KnowledgeSegment.id, KnowledgeSegment.metadata_)
                .filter(KnowledgeSegment.id.in_(segment_ids))
                .all()
            )
            meta_by_id = {str(row[0]): (row[1] or {}) for row in rows}
        except Exception:
            logger.debug("补齐片段定位元数据失败", exc_info=True)
            return documents
        for doc in documents:
            meta = getattr(doc, "metadata", None)
            if not isinstance(meta, dict):
                continue
            seg_meta = meta_by_id.get(str(meta.get("segment_id") or ""), {})
            if not isinstance(seg_meta, dict):
                continue
            for key in (
                "start_sec",
                "end_sec",
                "time_offset",
                "tier2_window",
                "anchor_type",
                "media_type",
                "speech_text",
                "speaker",
                "speaker_index",
                "ocr_blocks",
                "ocr_text",
                "image_width",
                "image_height",
                "frame_url",
                "scene_index",
            ):
                if meta.get(key) in (None, "") and seg_meta.get(key) not in (None, ""):
                    meta[key] = seg_meta[key]
        return documents

    @staticmethod
    def _apply_time_range(
        documents: list[LCDocument], retrieval_filter: RetrievalFilter | None
    ) -> list[LCDocument]:
        """按视频/音频片段的起止秒过滤（无时间范围的素材在显式时间过滤下被排除）。"""
        if retrieval_filter is None:
            return documents
        start = retrieval_filter.time_start
        end = retrieval_filter.time_end
        if start is None and end is None:
            return documents
        kept: list[LCDocument] = []
        for document in documents:
            metadata = getattr(document, "metadata", None) or {}
            seg_start = metadata.get("start_sec")
            seg_end = metadata.get("end_sec")
            try:
                seg_start_f = float(seg_start) if seg_start is not None else None
                seg_end_f = float(seg_end) if seg_end is not None else None
            except (TypeError, ValueError):
                seg_start_f = seg_end_f = None
            if seg_start_f is None and seg_end_f is None:
                continue
            if seg_start_f is None:
                seg_start_f = seg_end_f
            if seg_end_f is None:
                seg_end_f = seg_start_f
            if start is not None and seg_end_f < float(start):
                continue
            if end is not None and seg_start_f > float(end):
                continue
            kept.append(document)
        return kept

    @staticmethod
    def _apply_score_threshold(
        documents: list[LCDocument], retrieval_filter: RetrievalFilter | None
    ) -> list[LCDocument]:
        """对无分数语义的分支（全文为 0）不施加阈值，避免把结果全滤掉。

        仅当文档自带 retrieval=full_text 之外的真实分数时才过滤；
        向量分支已在 SQL 侧过滤，此处为全文/混合的兜底。
        """
        if retrieval_filter is None or retrieval_filter.score_threshold is None:
            return documents
        threshold = float(retrieval_filter.score_threshold)
        kept: list[LCDocument] = []
        for document in documents:
            retrieval = (document.metadata or {}).get("retrieval")
            if retrieval == "full_text":
                kept.append(document)
                continue
            if float((document.metadata or {}).get("score", 0) or 0) >= threshold:
                kept.append(document)
        return kept

    def _semantic_search_knowledge_base(
            self,
            knowledge_bases: list[KnowledgeBase],
            query: str,
            k: int,
            knowledge_scope: str | None = None,
            apply_rerank: bool = True,
            **vector_kwargs: Any,
    ) -> list[LCDocument]:
        documents: list[LCDocument] = []
        for knowledge_base in knowledge_bases:
            search_kwargs = dict(vector_kwargs)
            if not apply_rerank:
                search_kwargs["apply_rerank"] = False
            hits = self.knowledge_vector_service.search(
                knowledge_base, query, top_k=k,
                knowledge_scope=knowledge_scope, **search_kwargs,
            )
            for hit in hits:
                documents.append(LCDocument(
                    page_content=hit.get("content", ""),
                    metadata={
                        "knowledge_base_id": hit.get("knowledge_base_id") or str(knowledge_base.id),
                        "knowledge_document_id": hit.get("document_id"),
                        "segment_id": hit.get("segment_id"),
                        "source": "knowledge_base",
                        "score": hit.get("score", 0),
                        "retrieval": "semantic",
                    },
                ))
        documents.sort(key=lambda d: d.metadata.get("score", 0), reverse=True)
        return documents

    def _merge_visual_documents(
        self,
        documents: list[LCDocument],
        visual_documents: list[LCDocument],
        k: int,
    ) -> list[LCDocument]:
        """合并视觉补充召回，按 segment_id 去重并保持总数不超过 k。

        去重必要性：视频帧片段同时带有视觉描述文本，可能已被文本召回命中；
        若不去重，同一帧会以两条结果出现，挤占 top-k 名额。
        已有文本命中优先保留（文本分支已带真实分数且语义描述更完整）。
        """
        if not visual_documents:
            return documents

        seen = {
            document.metadata.get("segment_id")
            for document in documents
            if document.metadata.get("segment_id")
        }
        merged = list(documents)
        for document in visual_documents:
            segment_id = document.metadata.get("segment_id")
            if segment_id and segment_id in seen:
                continue
            if segment_id:
                seen.add(segment_id)
            merged.append(document)
        return merged[:k]

    def _visual_recall_knowledge_base(
            self,
            knowledge_bases: list[KnowledgeBase],
            query: str,
            k: int,
            retrieval_filter: RetrievalFilter | None,
            restricted_document_ids: list[UUID] | None,
    ) -> list[LCDocument]:
        """视觉向量补充召回：文本 query 跨模态召回视频关键帧。

        Qwen3-VL-Embedding 把文本/图片映射到**同一语义空间**，故文本 query 可直接
        与库内帧向量比对余弦相似度，无需融合排序；本通道与文本召回并行，由上层合并去重。

        三重成本/安全护栏（缺一不可）：
        1. 未注入视觉服务（未配置该能力）→ 直接跳过，检索照常工作；
        2. **预检库内是否有帧向量**→ 没有则不发编码调用（视觉编码按次计费，白跑纯浪费）；
        3. 过滤条件必须与文本检索同源下推，**不得绕过**分区/媒体类型/素材范围/标签。

        视觉是补充通道，任何异常都只记日志、返回空，**不得反噬主检索结果**。
        """
        service = getattr(self, "visual_embedding_service", None)
        if service is None:
            return []

        # 媒体类型过滤若明确排除了视频，则帧向量必然不在范围内——fail closed
        if retrieval_filter is not None and retrieval_filter.media_types:
            if DocumentMediaType.VIDEO.value not in retrieval_filter.media_types:
                return []

        # 标签过滤已收敛出的素材范围：空列表表示无命中，此时不应再发起编码
        document_ids = restricted_document_ids
        if document_ids == []:
            return []
        if retrieval_filter is not None and retrieval_filter.document_id is not None:
            if document_ids is None:
                document_ids = [retrieval_filter.document_id]
            else:
                document_ids = [d for d in document_ids if d == retrieval_filter.document_id]
                if not document_ids:
                    return []

        try:
            if not service.has_vectors([kb.id for kb in knowledge_bases]):
                return []

            documents: list[LCDocument] = []
            for knowledge_base in knowledge_bases:
                hits = service.search_by_text(
                    query=query,
                    knowledge_base_id=knowledge_base.id,
                    limit=k,
                    document_ids=document_ids,
                    partition_id=(
                        retrieval_filter.partition_id if retrieval_filter is not None else None
                    ),
                    media_types=(
                        retrieval_filter.media_types if retrieval_filter is not None else None
                    ),
                )
                for hit in hits:
                    documents.append(LCDocument(
                        page_content=hit.get("content", ""),
                        metadata={
                            "knowledge_base_id": str(knowledge_base.id),
                            "knowledge_document_id": hit.get("knowledge_document_id"),
                            "segment_id": hit.get("segment_id"),
                            "frame_url": hit.get("frame_url"),
                            "scene_index": hit.get("scene_index", 0),
                            "source": "knowledge_base",
                            "score": hit.get("score", 0),
                            "retrieval": "visual",
                        },
                    ))
            return documents
        except Exception:
            logging.exception("视觉向量补充召回失败，已降级为仅文本召回")
            return []

    def _full_text_search_knowledge_base(
            self,
            knowledge_base_ids: list[UUID],
            query: str,
            k: int,
            document_ids: list[UUID] | None = None,
    ) -> list[LCDocument]:
        keywords = self.jieba_service.extract_keywords(query, 10)
        if not keywords:
            return []

        segment_query = self.db.session.query(KnowledgeSegment).filter(
            KnowledgeSegment.knowledge_base_id.in_(knowledge_base_ids),
            KnowledgeSegment.enabled.is_(True),
            func.jsonb_exists_any(KnowledgeSegment.keywords, keywords),
        )
        # 受限素材范围必须同样作用于全文分支，否则会绕过分区/媒体类型/标签过滤
        if document_ids:
            segment_query = segment_query.filter(
                KnowledgeSegment.knowledge_document_id.in_(document_ids)
            )
        segments = segment_query.all()

        scored: list[tuple[int, KnowledgeSegment]] = []
        query_keyword_set = set(keywords)
        for segment in segments:
            overlap = len(set(segment.keywords or []) & query_keyword_set)
            if overlap > 0:
                scored.append((overlap, segment))

        scored.sort(key=lambda item: item[0], reverse=True)

        return [LCDocument(
            page_content=segment.content,
            metadata={
                "knowledge_base_id": str(segment.knowledge_base_id),
                "knowledge_document_id": str(segment.knowledge_document_id),
                "segment_id": str(segment.id),
                "source": "knowledge_base",
                "score": 0,
                "retrieval": "full_text",
            },
        ) for _, segment in scored[:k]]

    _CODE_TOKEN_PATTERN = None

    @classmethod
    def _extract_code_tokens(cls, query: str) -> list[str]:
        """提取查询里的「编号类」token（大小写字母+数字组合、长数字串）。"""
        import re as _re

        if cls._CODE_TOKEN_PATTERN is None:
            cls._CODE_TOKEN_PATTERN = _re.compile(
                r"[A-Za-z]{2,}[-_]?\d{2,}|\d{6,}"
            )
        tokens = []
        for match in cls._CODE_TOKEN_PATTERN.findall(str(query or "")):
            token = match.strip()
            if token and token.lower() not in {"2026", "2025", "2027"} and token not in tokens:
                tokens.append(token)
        return tokens[:4]

    def _code_token_search_knowledge_base(
            self,
            knowledge_base_ids: list[UUID],
            query: str,
            k: int,
            *,
            document_ids: list[UUID] | None = None,
    ) -> list[LCDocument]:
        """编号精确匹配：对 query 里的编号 token 做子串查询（置顶召回）。

        jieba 会把 `REQ-011` 切碎、向量对编号无语义，因此「查订单号/条款编号」
        必须靠精确子串。只用 LIKE 匹配单个 token，参数经 SQLAlchemy 绑定（无拼接）。
        """
        tokens = self._extract_code_tokens(query)
        if not tokens or not knowledge_base_ids:
            return []
        from sqlalchemy import or_

        from internal.model import KnowledgeSegment

        docs: list[LCDocument] = []
        try:
            base_query = self.db.session.query(KnowledgeSegment).filter(
                KnowledgeSegment.knowledge_base_id.in_(knowledge_base_ids),
                KnowledgeSegment.enabled.is_(True),
            )
            if document_ids:
                base_query = base_query.filter(
                    KnowledgeSegment.knowledge_document_id.in_(document_ids)
                )
            conditions = []
            for token in tokens:
                escaped = (
                    token.replace("\\", "\\\\")
                    .replace("%", "\\%")
                    .replace("_", "\\_")
                )
                conditions.append(KnowledgeSegment.content.ilike(f"%{escaped}%", escape="\\"))
            rows = base_query.filter(or_(*conditions)).limit(max(int(k), 1) * 2).all()
            for row in rows:
                docs.append(LCDocument(
                    page_content=row.content,
                    metadata={
                        "segment_id": str(row.id),
                        "knowledge_document_id": str(row.knowledge_document_id),
                        "knowledge_base_id": str(row.knowledge_base_id),
                        "source": "knowledge_base",
                        "retrieval": "code_token",
                        "score": 1.0,
                        "match_type": "code_token",
                    },
                ))
        except Exception:
            import logging

            logging.getLogger(__name__).warning(
                "编号精确匹配失败（跳过该路）", exc_info=True
            )
            return []
        return docs

    def _hybrid_search_knowledge_base(
            self,
            knowledge_bases: list[KnowledgeBase],
            knowledge_base_ids: list[UUID],
            query: str,
            k: int,
            knowledge_scope: str | None = None,
            account_id=None,
            restricted_document_ids: list[UUID] | None = None,
            vector_kwargs: dict | None = None,
    ) -> list[LCDocument]:
        # 混合检索统一在合并全文/编号路后执行一次 rerank，向量分支不再重复重排
        semantic_docs = self._semantic_search_knowledge_base(
            knowledge_bases, query, k,
            knowledge_scope=knowledge_scope, apply_rerank=False, **(vector_kwargs or {}),
        )
        full_text_docs = self._full_text_search_knowledge_base(
            knowledge_base_ids, query, k, document_ids=restricted_document_ids
        )
        # 编号类 token（REQ-011 / SF1234567890 / ORD_2026_001）在 jieba 全文与向量里
        # 都会被切碎，导致「查编号」几乎必错（2026-11-21 实测：REQ-011 命中第 9/15 章，
        # 而「第11章」「11 个工作日」都能命中）。这里做一路精确子串匹配并置顶。
        code_docs = self._code_token_search_knowledge_base(
            knowledge_base_ids, query, k, document_ids=restricted_document_ids
        )

        merged: list[LCDocument] = []
        seen_segment_ids: set[str] = set()
        for document in code_docs + semantic_docs + full_text_docs:
            segment_id = document.metadata.get("segment_id")
            if segment_id and segment_id in seen_segment_ids:
                continue
            if segment_id:
                seen_segment_ids.add(segment_id)
            merged.append(document)

        semantic_scores = {d.metadata.get("segment_id"): d.metadata.get("score", 0) for d in semantic_docs}
        code_ids = {d.metadata.get("segment_id") for d in code_docs}
        merged.sort(
            key=lambda d: (
                d.metadata.get("segment_id") in code_ids,
                d.metadata.get("segment_id") in semantic_scores,
                d.metadata.get("score", 0),
            ),
            reverse=True,
        )

        rerank_service = getattr(self, "rerank_service", None)
        if rerank_service is not None:
            try:
                merged = rerank_service.rerank_documents(query, merged, top_n=k, account_id=account_id)
            except Exception:
                pass

        return merged

    def layered_search(
            self,
            account_id: UUID,
            query: str,
            knowledge_base_ids: list[UUID],
            retrieval_config: dict | None = None,
            top_k_per_layer: int | None = None,
            retrieval_filter: RetrievalFilter | None = None,
    ) -> list[SearchResult]:
        """分层检索：将 knowledge_base_ids 按 knowledge_scope 分组为 5 层，对每层独立调用
        search_in_knowledge_base，严格按作用域隔离检索，合并结果时保留来源作用域标记。

        架构文档 11.4 要求：
        - 分层：user_memory / user_content / project / tenant / system
        - 作用域隔离：不跨作用域合并向量，用户个人库结果不混入系统级结果
        - 结果保留来源作用域，供下游 ResultSynthesizer 区分系统规则 vs 用户偏好

        :param account_id: 账户 ID（透传给 search_in_knowledge_base 用于命中统计）
        :param query: 检索 query
        :param knowledge_base_ids: 待检索的知识库 ID 列表
        :param retrieval_config: 检索配置，支持 retrieval_strategy / k
        :param top_k_per_layer: 每层取多少条；None 时使用 retrieval_config 中的 k（默认 4）
        :return: List[SearchResult]，按作用域优先级顺序合并
        """
        retrieval_config = retrieval_config or {}
        retrieval_strategy = retrieval_config.get(
            "retrieval_strategy", RetrievalStrategy.HYBRID.value
        )
        k = int(retrieval_config.get("k", 4) or 4)
        # 每层 top_k：显式传入优先；否则使用全局 k（相当于每层平均分配 top_k 的上限）
        layer_top_k = int(top_k_per_layer) if top_k_per_layer is not None else k

        # 1.查询所有启用的知识库，按 knowledge_scope 分组（严格隔离，不跨作用域合并向量）
        knowledge_bases = self.db.session.query(KnowledgeBase).filter(
            KnowledgeBase.id.in_(knowledge_base_ids),
            KnowledgeBase.enabled.is_(True),
        ).all()
        if not knowledge_bases:
            return []

        layers: dict[str, list[UUID]] = {}
        for kb in knowledge_bases:
            scope = kb.knowledge_scope or KnowledgeScope.USER_CONTENT.value
            layers.setdefault(scope, []).append(kb.id)

        # 2.按作用域优先级顺序逐层独立检索，保留来源作用域标记
        results: list[SearchResult] = []
        for scope in _LAYERED_SCOPE_ORDER:
            scope_kb_ids = layers.get(scope)
            if not scope_kb_ids:
                continue
            # 显式传入 knowledge_scope 强化隔离：向量库 metadata 过滤 + 此处分组双重保证
            documents = self.search_in_knowledge_base(
                knowledge_base_ids=scope_kb_ids,
                query=query,
                account_id=account_id,
                retrieval_strategy=retrieval_strategy,
                k=layer_top_k,
                knowledge_scope=scope,
                retrieval_filter=retrieval_filter,
            )
            for doc in documents:
                metadata = doc.metadata or {}
                carried = {
                    "retrieval": metadata.get("retrieval", ""),
                    "source": metadata.get("source", "knowledge_base"),
                }
                # 透传定位字段：文档/片段/时间/帧/分数，供上层精确取用（此前只留文本）
                for key in (
                    "frame_url",
                    "scene_index",
                    "start_sec",
                    "end_sec",
                    "time_offset",
                    "tier2_window",
                    "anchor_type",
                    "media_type",
                    "speech_text",
                    "speaker",
                    "speaker_index",
                    "ocr_text",
                    "ocr_blocks",
                    "image_width",
                    "image_height",
                    "query_expansion",
                    "expanded_query",
                    "score",
                    "retrieval",
                    "source",
                ):
                    if metadata.get(key) not in (None, ""):
                        carried[key] = metadata.get(key)
                results.append(SearchResult(
                    content=doc.page_content,
                    score=float(metadata.get("score", 0) or 0),
                    knowledge_base_id=str(metadata.get("knowledge_base_id", "") or ""),
                    knowledge_scope=scope,
                    document_id=str(metadata.get("knowledge_document_id", "") or ""),
                    segment_id=str(metadata.get("segment_id", "") or ""),
                    metadata=carried,
                ))

        return results

    def create_knowledge_retrieval_tool(
            self,
            flask_app: Any,
            knowledge_base_ids: list[UUID],
            account_id: UUID,
            retrieval_strategy: str = RetrievalStrategy.HYBRID.value,
            k: int = 4,
            top_k_per_layer: int | None = None,
            default_score_threshold: float | None = None,
    ) -> BaseTool:
        """构建结构化知识库检索工具（search_knowledge_base）。

        返回 JSON（hits 含 document_id/name、segment_id、score、时间区间、帧地址、
        retrieval 路线、来源作用域），并支持：
        - k / retrieval_strategy / document_id / time_start / time_end 精确收窄；
        - knowledge_base_id 支持 UUID 或名称，且允许已绑定/系统库；
        - image_url 走视觉向量以图搜图（不再只支持文本 query）。
        """
        import json as _json

        class KnowledgeRetrievalInput(BaseModel):
            query: str = Field(
                default="",
                description="知识库搜索 query；使用 image_url 做以图搜图时可留空",
            )
            knowledge_base_id: str | None = Field(
                default=None,
                description="可选，限定在某个知识库内检索（可传知识库名称或 UUID）；不传则检索当前已绑定的全部知识库",
            )
            partition_id: str | None = Field(default=None, description="可选，限定在某分区内检索，传分区 ID")
            media_types: list[str] | None = Field(
                default=None,
                description="可选，限定素材类型，取值 image/video/audio/document",
            )
            tags: list[str] | None = Field(
                default=None,
                description="可选，限定素材标签名，多个标签取并集",
            )
            score_threshold: float | None = Field(
                default=None, description="可选，相似度下限（0~1），低于该值的结果不返回"
            )
            document_id: str | None = Field(
                default=None,
                description="可选，限定单个素材（document_id，UUID）；适合已知要查某个文件时使用",
            )
            image_group_id: str | None = Field(
                default=None,
                description="可选，限定某个图片组（多图关联集合，UUID）内的图片素材",
            )
            image_url: str | None = Field(
                default=None,
                description="可选，图片 URL 或 data:image/...;base64,...；以图搜图匹配库内图片/视频关键帧",
            )
            k: int | None = Field(default=None, description="可选，返回条数（1~20），默认沿用工具默认 k")
            retrieval_strategy: str | None = Field(
                default=None,
                description="可选，检索策略：semantic / full_text / hybrid，默认沿用工具默认策略",
            )
            time_start: float | None = Field(
                default=None,
                description="可选，只返回时间区间与 [time_start, time_end] 相交的音视频片段（秒）",
            )
            time_end: float | None = Field(
                default=None,
                description="可选，时间范围的结束秒；可与 time_start 单独或用使用",
            )

        @tool(KNOWLEDGE_RETRIEVAL_TOOL_NAME, args_schema=KnowledgeRetrievalInput)
        def knowledge_retrieval(
            query: str = "",
            knowledge_base_id: str | None = None,
            partition_id: str | None = None,
            media_types: list[str] | None = None,
            tags: list[str] | None = None,
            score_threshold: float | None = None,
            document_id: str | None = None,
            image_group_id: str | None = None,
            image_url: str | None = None,
            k: int | None = None,
            retrieval_strategy: str | None = None,
            time_start: float | None = None,
            time_end: float | None = None,
        ) -> str:
            """检索用户知识库。返回结构化命中（文档/片段/时间/分数/帧地址），可按库/分区/类型/标签/单文件/时间/图片精确限定。"""
            from internal.model import KnowledgeBase, KnowledgeDocument
            from internal.service.knowledge_tag_service import KnowledgeTagService

            query_text = str(query or "").strip()
            if not query_text and not str(image_url or "").strip():
                return _json.dumps(
                    {"ok": False, "error": "query 与 image_url 至少提供一个"},
                    ensure_ascii=False,
                )

            effective_kb_ids = [UUID(str(item)) for item in knowledge_base_ids]
            if knowledge_base_id:
                ref = str(knowledge_base_id).strip()
                session = getattr(getattr(self, "db", None), "session", None)
                try:
                    ref_uuid = UUID(ref)
                except (TypeError, ValueError):
                    ref_uuid = None
                    if session is None:
                        return _json.dumps(
                            {"ok": False, "error": "知识库 ID 不合法"},
                            ensure_ascii=False,
                        )
                if session is None:
                    return _json.dumps(
                        {"ok": False, "error": "未找到你名下的该知识库"},
                        ensure_ascii=False,
                    )
                kb_query = session.query(KnowledgeBase).filter(
                    KnowledgeBase.enabled.is_(True)
                )
                candidate = (
                    kb_query.filter(KnowledgeBase.id == ref_uuid).first()
                    if ref_uuid is not None
                    else kb_query.filter(KnowledgeBase.name == ref).first()
                )
                allowed = candidate is not None and (
                    candidate.id in effective_kb_ids
                    or candidate.owner_account_id == account_id
                    or candidate.knowledge_scope == KnowledgeScope.SYSTEM.value
                )
                if not allowed:
                    return _json.dumps(
                        {"ok": False, "error": "未找到你名下的该知识库"},
                        ensure_ascii=False,
                    )
                effective_kb_ids = [candidate.id]

            if partition_id:
                try:
                    UUID(str(partition_id))
                except (TypeError, ValueError):
                    return _json.dumps(
                        {"ok": False, "error": "分区 ID 不合法"}, ensure_ascii=False
                    )
            parsed_document_id = None
            if document_id:
                try:
                    parsed_document_id = UUID(str(document_id))
                except (TypeError, ValueError):
                    return _json.dumps(
                        {"ok": False, "error": "素材 ID 不合法"}, ensure_ascii=False
                    )
            parsed_image_group_id = None
            if image_group_id:
                try:
                    parsed_image_group_id = UUID(str(image_group_id))
                except (TypeError, ValueError):
                    return _json.dumps(
                        {"ok": False, "error": "图片组 ID 不合法"}, ensure_ascii=False
                    )

            chosen_strategy = str(retrieval_strategy or retrieval_strategy_default).strip().lower()
            if chosen_strategy not in {
                RetrievalStrategy.SEMANTIC.value,
                RetrievalStrategy.FULL_TEXT.value,
                RetrievalStrategy.HYBRID.value,
            }:
                return _json.dumps(
                    {"ok": False, "error": "retrieval_strategy 取值不合法"},
                    ensure_ascii=False,
                )
            k_value = max(1, min(int(k if k is not None else k_default), 20))
            effective_threshold = (
                score_threshold
                if score_threshold is not None
                else default_score_threshold
            )
            retrieval_filter = self._build_retrieval_filter(
                partition_id=partition_id,
                media_types=media_types,
                tags=tags,
                score_threshold=effective_threshold,
                document_id=parsed_document_id,
                image_group_id=parsed_image_group_id,
                time_start=time_start,
                time_end=time_end,
            )

            def _enrich_hits(raw_hits: list[dict]) -> str:
                kb_ids = [h.get("knowledge_base_id") for h in raw_hits if h.get("knowledge_base_id")]
                doc_ids = [h.get("document_id") for h in raw_hits if h.get("document_id")]
                kb_names: dict[str, str] = {}
                doc_names: dict[str, str] = {}
                if kb_ids:
                    for row in (
                        self.db.session.query(KnowledgeBase.id, KnowledgeBase.name)
                        .filter(KnowledgeBase.id.in_([UUID(str(x)) for x in set(kb_ids)]))
                        .all()
                    ):
                        kb_names[str(row[0])] = row[1] or ""
                if doc_ids:
                    for row in (
                        self.db.session.query(KnowledgeDocument.id, KnowledgeDocument.name)
                        .filter(KnowledgeDocument.id.in_([UUID(str(x)) for x in set(doc_ids)]))
                        .all()
                    ):
                        doc_names[str(row[0])] = row[1] or ""
                group_map: dict[str, list[dict[str, str]]] = {}
                if doc_ids:
                    try:
                        from internal.model import KnowledgeImageGroup, KnowledgeImageGroupItem

                        normalized_doc_ids = [UUID(str(x)) for x in set(doc_ids)]
                        group_rows = (
                            self.db.session.query(
                                KnowledgeImageGroupItem.knowledge_document_id,
                                KnowledgeImageGroup.id,
                                KnowledgeImageGroup.name,
                            )
                            .join(
                                KnowledgeImageGroup,
                                KnowledgeImageGroup.id == KnowledgeImageGroupItem.group_id,
                            )
                            .filter(
                                KnowledgeImageGroupItem.knowledge_document_id.in_(normalized_doc_ids)
                            )
                            .all()
                        )
                        for doc_uuid, group_id, group_name in group_rows:
                            group_map.setdefault(str(doc_uuid), []).append(
                                {"id": str(group_id), "name": str(group_name or "")}
                            )
                    except Exception:
                        logger.debug("检索命中补充图片组信息失败", exc_info=True)
                for hit in raw_hits:
                    hit["knowledge_base_name"] = kb_names.get(str(hit.get("knowledge_base_id") or ""), "")
                    hit["document_name"] = doc_names.get(str(hit.get("document_id") or ""), "")
                    hit["image_groups"] = group_map.get(str(hit.get("document_id") or ""), [])
                return _json.dumps(
                    {"ok": True, "count": len(raw_hits), "hits": raw_hits},
                    ensure_ascii=False,
                )

            image_ref = str(image_url or "").strip()
            if image_ref:
                service = getattr(self, "visual_embedding_service", None)
                if service is None:
                    return _json.dumps(
                        {"ok": False, "error": "视觉向量服务未配置"},
                        ensure_ascii=False,
                    )
                try:
                    from internal.core.tools.builtin_tools.providers.vision_tools.vision_analyze import (
                        _resolve_image_data_uri,
                    )

                    data_uri = _resolve_image_data_uri(image_ref)
                except Exception as exc:
                    return _json.dumps(
                        {"ok": False, "error": f"图片读取失败：{exc}"},
                        ensure_ascii=False,
                    )
                with app_session_scope():
                    kb_rows = (
                        self.db.session.query(KnowledgeBase)
                        .filter(
                            KnowledgeBase.id.in_(effective_kb_ids),
                            KnowledgeBase.enabled.is_(True),
                        )
                        .all()
                    )
                    tag_document_ids = self._resolve_tag_document_ids(retrieval_filter) if retrieval_filter else None
                    if tag_document_ids == []:
                        return _json.dumps({"ok": True, "count": 0, "hits": []}, ensure_ascii=False)
                    raw_hits: list[dict] = []
                    for kb in kb_rows:
                        doc_ids = tag_document_ids
                        if retrieval_filter is not None and retrieval_filter.document_id is not None:
                            if doc_ids is None:
                                doc_ids = [retrieval_filter.document_id]
                            else:
                                doc_ids = [d for d in doc_ids if d == retrieval_filter.document_id]
                        if doc_ids == []:
                            continue
                        hits = service.search_by_image(
                            image_uri=data_uri,
                            knowledge_base_id=kb.id,
                            limit=max(k_value * 3, 24),
                            document_ids=doc_ids,
                            partition_id=retrieval_filter.partition_id if retrieval_filter else None,
                            media_types=retrieval_filter.media_types if retrieval_filter else None,
                        )
                        for item in hits:
                            raw_hits.append(
                                {
                                    "content": item.get("content", ""),
                                    "score": float(item.get("score", 0) or 0),
                                    "knowledge_scope": kb.knowledge_scope,
                                    "knowledge_base_id": str(kb.id),
                                    "document_id": str(item.get("knowledge_document_id") or ""),
                                    "segment_id": str(item.get("segment_id") or ""),
                                    "retrieval": "visual_image",
                                    "frame_url": item.get("frame_url", ""),
                                    "scene_index": item.get("scene_index", 0),
                                }
                            )
                    raw_hits.sort(key=lambda h: h.get("score", 0), reverse=True)
                    filtered = []
                    for hit in raw_hits:
                        if effective_threshold is not None and hit["score"] < float(effective_threshold):
                            continue
                        filtered.append(hit)
                    return _enrich_hits(filtered[:k_value])

            with app_session_scope():
                search_results = self.layered_search(
                    account_id=account_id,
                    query=query_text,
                    knowledge_base_ids=effective_kb_ids,
                    retrieval_config={
                        "retrieval_strategy": chosen_strategy,
                        "k": k_value,
                    },
                    top_k_per_layer=top_k_per_layer,
                    retrieval_filter=retrieval_filter,
                )
                raw_hits = []
                for result in search_results:
                    meta = result.metadata or {}
                    raw_hits.append(
                        {
                            "content": result.content,
                            "score": float(result.score or 0),
                            "knowledge_scope": result.knowledge_scope,
                            "knowledge_base_id": result.knowledge_base_id,
                            "document_id": result.document_id,
                            "segment_id": result.segment_id,
                            "retrieval": meta.get("retrieval", ""),
                            "start_sec": meta.get("start_sec"),
                            "end_sec": meta.get("end_sec"),
                            "frame_url": meta.get("frame_url", ""),
                            "scene_index": meta.get("scene_index", 0),
                            "media_type": meta.get("media_type"),
                            "speaker": meta.get("speaker"),
                            "speaker_index": meta.get("speaker_index"),
                            "ocr_text": meta.get("ocr_text", ""),
                            "ocr_blocks": meta.get("ocr_blocks") or [],
                            "source": meta.get("source"),
                        }
                    )
                if not raw_hits:
                    return _json.dumps(
                        {"ok": True, "count": 0, "hits": [], "message": "知识库内没有检索到对应内容"},
                        ensure_ascii=False,
                    )
                return _enrich_hits(raw_hits)

        # 工厂参数名被闭包引用；保存为独立局部变量避免被内部参数 k 覆盖
        retrieval_strategy_default = retrieval_strategy
        k_default = int(k or 4)
        return knowledge_retrieval

    def _build_retrieval_filter(
        self,
        *,
        partition_id: str | None = None,
        media_types: list[str] | None = None,
        tags: list[str] | None = None,
        score_threshold: float | None = None,
        document_id=None,
        image_group_id=None,
        time_start: float | None = None,
        time_end: float | None = None,
    ) -> RetrievalFilter | None:
        """把工具入参组装成 RetrievalFilter；全部为空时返回 None（不过滤）。

        标签名会解析为 tag_id；名称解析不到任何标签时返回空 tag_ids 的 filter，
        由检索层 fail closed 处理（返回空结果而非退化为不过滤）。
        """
        parsed_partition_id: UUID | None = None
        if partition_id:
            try:
                parsed_partition_id = UUID(str(partition_id))
            except (TypeError, ValueError):
                logger.warning("检索工具收到非法 partition_id=%s，忽略该过滤", partition_id)

        normalized_media_types = [item for item in (media_types or []) if item]
        normalized_tags = [item.strip() for item in (tags or []) if item and item.strip()]

        if not (
            parsed_partition_id
            or normalized_media_types
            or normalized_tags
            or score_threshold is not None
            or document_id is not None
            or image_group_id is not None
            or time_start is not None
            or time_end is not None
        ):
            return None

        tag_ids: list[UUID] | None = None
        if normalized_tags:
            service = getattr(self, "knowledge_tag_service", None)
            # 显式保留空列表语义：有标签名但解析不到 => tag_ids=[] => 检索层 fail closed。
            # 若此处写成 `or None`，就会静默退化成「不过滤」并召回全库。
            tag_ids = (
                list(service.resolve_tag_ids_by_names(normalized_tags))
                if service is not None
                else []
            )

        return RetrievalFilter(
            partition_id=parsed_partition_id,
            media_types=normalized_media_types or None,
            tag_ids=tag_ids,
            score_threshold=score_threshold,
            document_id=document_id,
            image_group_id=image_group_id,
            time_start=time_start,
            time_end=time_end,
        )



