import logging
from datetime import UTC, datetime

from injector import inject

from internal.entity.knowledge_entity import (
    ExternalAuthorizationStatus,
    ExternalSyncStatus,
    KnowledgeScope,
    OperationContext,
)
from internal.exception import NotFoundException
from internal.model import Account, ExternalDataSource, KnowledgeBase, KnowledgeDocument, KnowledgeSegment
from internal.service.external_data_source_connector_factory import ConnectorFactory
from internal.service.external_data_source_credentials import (
    decrypt_config,
    encrypt_config,
)
from internal.service.knowledge_vector_service import KnowledgeVectorService
from internal.service.storage_quota_service import StorageQuotaService
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)


class MockExternalConnector:
    def __init__(self, documents: list[dict[str, str]] | None = None):
        self.documents = documents or []

    def sync(self, data_source: ExternalDataSource, config: dict | None = None) -> list[dict[str, str]]:
        return self.documents


class ExternalDataSourceService(BaseService):
    @inject
    def __init__(
        self,
        db: SQLAlchemy,
        connector=None,
        knowledge_vector_service: KnowledgeVectorService = None,
        storage_quota_service: StorageQuotaService = None,
    ):
        self.db = db
        self.connector = connector
        self.connector_factory = ConnectorFactory()
        # 向量库服务，用于将同步的 segment 写入向量索引
        self.knowledge_vector_service = knowledge_vector_service
        # 存储配额服务：外部数据源同步产物纳入配额校验（KB-P5-C）
        self.storage_quota_service = storage_quota_service

    def create_connection(
        self,
        *,
        account: Account,
        knowledge_base: KnowledgeBase,
        source_type: str,
        source_name: str,
        config: dict,
    ) -> ExternalDataSource:
        if not self._can_bind_base(account, knowledge_base):
            raise NotFoundException("知识库不存在")
        return self.create(
            ExternalDataSource,
            owner_account_id=account.id,
            owner_admin_user_id=None,
            knowledge_base_id=knowledge_base.id,
            source_type=source_type,
            source_name=source_name,
            authorization_status=ExternalAuthorizationStatus.PENDING.value,
            sync_status=ExternalSyncStatus.IDLE.value,
            config=encrypt_config({**config, "operation_context": OperationContext.USER.value}),
        )

    def authorize_data_source(
        self,
        data_source_id,
        account: Account,
        auth_config: dict,
    ) -> ExternalDataSource:
        data_source = self._get_owned_data_source(data_source_id, account)
        # 把本次提交的凭证合并进 config 并加密落库，避免「先创建后授权」时凭证丢失
        merged = {**(data_source.config or {}), **(auth_config or {})}
        data_source.config = encrypt_config(merged)
        connector = self.connector_factory.get_connector(data_source.source_type)
        data_source.authorization_status = connector.authorize(
            data_source,
            auth_config or {},
            config=decrypt_config(data_source.config),
        )
        self.db.session.add(data_source)
        self.db.session.commit()
        return data_source

    @staticmethod
    def _sync_doc_key(document) -> str:
        if isinstance(document, dict):
            return str(
                document.get("id")
                or document.get("remote_id")
                or document.get("name")
                or "external_document"
            ).strip()
        metadata = getattr(document, "metadata_", None)
        if isinstance(metadata, dict):
            key = metadata.get("remote_document_id") or metadata.get("remote_document_name")
            if key:
                return str(key)
        return str(getattr(document, "name", "") or "").strip()

    def _doc_sync_bytes(self, doc: KnowledgeDocument) -> int:
        metadata = getattr(doc, "metadata_", None)
        if isinstance(metadata, dict) and metadata.get("sync_bytes") is not None:
            try:
                return max(0, int(metadata.get("sync_bytes") or 0))
            except (TypeError, ValueError):
                pass
        segments = (
            self.db.session.query(KnowledgeSegment)
            .filter(KnowledgeSegment.knowledge_document_id == doc.id)
            .all()
        )
        return sum(len(str(seg.content or "").encode("utf-8")) for seg in segments)

    def _delete_doc_segments(self, doc: KnowledgeDocument) -> int:
        segments = (
            self.db.session.query(KnowledgeSegment)
            .filter(KnowledgeSegment.knowledge_document_id == doc.id)
            .all()
        )
        for segment in segments:
            try:
                if self.knowledge_vector_service is not None:
                    self.knowledge_vector_service.remove_segment(segment)
            except Exception:
                logger.warning("清理外部同步旧向量失败 segment=%s", getattr(segment, "id", ""), exc_info=True)
        if segments:
            self.db.session.query(KnowledgeSegment).filter(
                KnowledgeSegment.knowledge_document_id == doc.id,
            ).delete(synchronize_session=False)
        return len(segments)

    def _replace_sync_segments(
        self,
        *,
        knowledge_doc: KnowledgeDocument,
        content: str,
        account: Account,
        knowledge_base: KnowledgeBase | None,
        operation_context: str,
    ) -> int:
        from internal.service.jieba_service import JiebaService

        segment_count = 0
        for idx, segment_text in enumerate(self._split_document(content)):
            keywords = JiebaService.extract_keywords(segment_text, 10)
            segment = self.create(
                KnowledgeSegment,
                knowledge_base_id=knowledge_doc.knowledge_base_id,
                knowledge_document_id=knowledge_doc.id,
                owner_account_id=account.id,
                position=idx + 1,
                content=segment_text,
                keywords=keywords,
                metadata_={"source": "external_sync", "operation_context": operation_context},
                character_count=len(segment_text),
                status="completed",
                enabled=True,
            )
            segment_count += 1
            self._index_segment_safely(segment, knowledge_base)
        return segment_count

    def _persist_sync_state(
        self,
        data_source: ExternalDataSource,
        *,
        status: str,
        error: str | None = None,
        synced_at: bool = False,
    ) -> None:
        """显式提交同步状态（直接赋属性不会触发 BaseService 的 auto_commit）。"""
        data_source.sync_status = status
        if error is not None:
            data_source.last_error = error
        if synced_at:
            data_source.last_synced_at = datetime.now(UTC).replace(tzinfo=None)
        with self.db.auto_commit():
            self.db.session.add(data_source)

    def manual_sync(self, data_source_id, account: Account) -> dict[str, object]:
        import hashlib

        data_source = self._get_owned_data_source(data_source_id, account)
        if data_source.authorization_status != ExternalAuthorizationStatus.GRANTED.value:
            raise ValueError("数据源未授权，请先完成授权")
        connector = self.connector or self.connector_factory.get_connector(data_source.source_type)
        data_source.sync_status = ExternalSyncStatus.SYNCING.value
        try:
            documents = connector.sync(data_source, config=decrypt_config(data_source.config))
        except Exception as exc:
            error_text = str(exc)
            self._persist_sync_state(
                data_source,
                status=ExternalSyncStatus.FAILED.value,
                error=error_text,
            )
            return {
                "sync_status": ExternalSyncStatus.FAILED.value,
                "document_count": 0,
                "last_error": error_text,
            }

        operation_context = OperationContext.USER.value
        knowledge_base = self._get_knowledge_base(data_source.knowledge_base_id)

        existing_docs = (
            self.db.session.query(KnowledgeDocument)
            .filter(
                KnowledgeDocument.knowledge_base_id == data_source.knowledge_base_id,
                KnowledgeDocument.source_type == data_source.source_type,
                KnowledgeDocument.source_id == str(data_source.id),
            )
            .all()
        )
        existing_by_key = {self._sync_doc_key(doc): doc for doc in existing_docs}

        incoming = []
        for document in documents:
            name = str(document.get("name") or "external_document")
            content = str(document.get("content") or "")
            key = self._sync_doc_key(document)
            content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
            incoming.append((key, name, content, content_hash))
        incoming_keys = {key for key, _, _, _ in incoming}

        old_bytes = sum(self._doc_sync_bytes(doc) for doc in existing_by_key.values())
        new_bytes = sum(len(content.encode("utf-8")) for _, _, content, _ in incoming)
        net_delta = new_bytes - old_bytes

        quota_consumed = 0
        if net_delta > 0 and self.storage_quota_service is not None:
            try:
                self.storage_quota_service.consume_quota(account.id, net_delta)
                quota_consumed = net_delta
            except Exception as exc:
                error_text = f"存储配额不足或扣减失败：{exc}"
                self._persist_sync_state(
                    data_source,
                    status=ExternalSyncStatus.FAILED.value,
                    error=error_text,
                )
                return {
                    "sync_status": ExternalSyncStatus.FAILED.value,
                    "document_count": 0,
                    "last_error": error_text,
                }

        segment_count = 0
        try:
            for key, doc in existing_by_key.items():
                if key not in incoming_keys:
                    self._delete_doc_segments(doc)
                    self.delete(doc)

            for key, name, content, content_hash in incoming:
                existing = existing_by_key.get(key)
                metadata_base = {
                    "external_data_source_id": str(data_source.id),
                    "remote_document_id": key,
                    "remote_document_name": name,
                    "operation_context": operation_context,
                    "sync_hash": content_hash,
                    "sync_bytes": len(content.encode("utf-8")),
                }
                if existing is not None:
                    old_metadata = existing.metadata_ if isinstance(existing.metadata_, dict) else {}
                    if (
                        old_metadata.get("sync_hash") == content_hash
                        and str(getattr(existing, "status", "")) == "completed"
                    ):
                        merged = dict(old_metadata)
                        merged.update(metadata_base)
                        self.update(existing, metadata_=merged)
                        continue
                    self._delete_doc_segments(existing)
                    base_metadata = {**old_metadata, **metadata_base}
                    base_metadata.pop("sync_hash", None)
                    base_metadata.pop("sync_bytes", None)
                    # 先标记为 processing 并清掉旧 hash，段重建完成后再写新 hash；
                    # 中途失败时下次同步会识别为未完成并重试，不会「hash 命中但零段」。
                    self.update(
                        existing,
                        name=name,
                        character_count=len(content),
                        status="processing",
                        error="",
                        metadata_=base_metadata,
                    )
                    knowledge_doc = existing
                else:
                    base_metadata = {
                        k: v for k, v in metadata_base.items() if k not in ("sync_hash", "sync_bytes")
                    }
                    knowledge_doc = self.create(
                        KnowledgeDocument,
                        knowledge_base_id=data_source.knowledge_base_id,
                        owner_account_id=account.id,
                        name=name,
                        content_type="document",
                        source_type=data_source.source_type,
                        source_id=str(data_source.id),
                        metadata_=base_metadata,
                        character_count=len(content),
                        status="processing",
                    )
                doc_segment_count = self._replace_sync_segments(
                    knowledge_doc=knowledge_doc,
                    content=content,
                    account=account,
                    knowledge_base=knowledge_base,
                    operation_context=operation_context,
                )
                self.update(
                    knowledge_doc,
                    status="completed",
                    error="",
                    metadata_={**base_metadata, **metadata_base},
                )
                segment_count += doc_segment_count
            cursor = next((d.get("cursor") for d in documents if d and d.get("cursor")), None)
            if cursor:
                data_source.sync_cursor = cursor
        except Exception as exc:
            if quota_consumed and self.storage_quota_service is not None:
                try:
                    self.storage_quota_service.release_usage(account.id, quota_consumed)
                except Exception:
                    logger.warning("释放外部数据源同步预占配额失败", exc_info=True)
            error_text = str(exc)
            self._persist_sync_state(
                data_source,
                status=ExternalSyncStatus.FAILED.value,
                error=error_text,
            )
            return {
                "sync_status": ExternalSyncStatus.FAILED.value,
                "document_count": 0,
                "last_error": error_text,
            }

        if net_delta < 0 and self.storage_quota_service is not None:
            try:
                self.storage_quota_service.release_usage(account.id, -net_delta)
            except Exception:
                logger.warning("释放外部数据源同步差量配额失败", exc_info=True)

        self._persist_sync_state(
            data_source,
            status=ExternalSyncStatus.SUCCESS.value,
            error="",
            synced_at=True,
        )
        return {
            "sync_status": ExternalSyncStatus.SUCCESS.value,
            "document_count": len(incoming),
            "segment_count": segment_count,
        }

    def list_data_sources(self, account: Account, status: str = "") -> list[ExternalDataSource]:
        query = self.db.session.query(ExternalDataSource).filter_by(owner_account_id=account.id)
        if status:
            query = query.filter(ExternalDataSource.sync_status == status)
        return query.order_by(ExternalDataSource.created_at.desc()).all()

    def get_data_source(self, data_source_id, account: Account) -> ExternalDataSource:
        return self._get_owned_data_source(data_source_id, account)

    def delete_data_source(
        self,
        data_source_id,
        account: Account,
        *,
        retention_days: int | None = None,
        agent_id=None,
    ) -> None:
        data_source = self._get_owned_data_source(data_source_id, account)
        # 进入平台回收站：快照（含授权配置），物理删除原表，留存期内可在回收站恢复
        from internal.service.recycle_bin_service import RecycleBinService

        deleted = RecycleBinService().delete_resource(
            resource_type="external_data_source",
            resource_id=data_source.id,
            resource_key=str(data_source.id),
            resource_name=data_source.source_name,
            deleted_by=str(account.id),
            deleted_by_type="user",
            retention_days=retention_days,
            agent_id=agent_id,
        )
        if not deleted:
            raise NotFoundException("外部数据源不存在")

    def _list_auto_sync_candidates(self) -> list[ExternalDataSource]:
        """自动同步候选：已授权且当前不在同步中的全部数据源（跨账号）。"""
        return (
            self.db.session.query(ExternalDataSource)
            .filter(
                ExternalDataSource.authorization_status == ExternalAuthorizationStatus.GRANTED.value,
                ExternalDataSource.sync_status != ExternalSyncStatus.SYNCING.value,
            )
            .all()
        )

    def auto_sync_all(self) -> dict[str, int]:
        """定时任务入口：逐个同步候选数据源，单条失败不影响其他。

        Returns:
            ``{"scanned": int, "synced": int, "failed": int}``
        """
        candidates = self._list_auto_sync_candidates()
        synced = 0
        failed = 0
        for data_source in candidates:
            owner = (
                self.db.session.query(Account)
                .filter(Account.id == data_source.owner_account_id)
                .one_or_none()
            )
            if owner is None:
                continue
            try:
                result = self.manual_sync(data_source.id, owner)
                if result.get("sync_status") == ExternalSyncStatus.SUCCESS.value:
                    synced += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
                logger.warning(
                    "外部数据源自动同步失败 data_source_id=%s", data_source.id, exc_info=True
                )
        return {"scanned": len(candidates), "synced": synced, "failed": failed}

    def _get_owned_data_source(self, data_source_id, account: Account) -> ExternalDataSource:
        data_source = (
            self.db.session.query(ExternalDataSource)
            .filter_by(id=data_source_id)
            .one_or_none()
        )
        if data_source is None or data_source.owner_account_id != account.id:
            raise NotFoundException("外部数据源不存在")
        return data_source

    def _get_knowledge_base(self, knowledge_base_id) -> KnowledgeBase | None:
        """根据知识库id查询知识库，用于向量索引时获取作用域等信息"""
        if not knowledge_base_id:
            return None
        return (
            self.db.session.query(KnowledgeBase)
            .filter_by(id=knowledge_base_id)
            .one_or_none()
        )

    def _index_segment_safely(self, segment: KnowledgeSegment, knowledge_base: KnowledgeBase | None) -> None:
        """将 segment 写入向量索引，失败不阻断同步主流程，仅记录 error 状态"""
        # 向量库服务或知识库未就绪时跳过（例如测试环境或知识库被删除）
        if self.knowledge_vector_service is None or knowledge_base is None:
            return
        try:
            self.knowledge_vector_service.index_segment(segment, knowledge_base)
        except Exception as exc:
            # 向量索引失败不阻断同步主流程，记录 error 状态便于后续排查
            logger.warning(
                "外部数据源同步写入向量索引失败 segment_id=%s 错误信息:%s",
                getattr(segment, "id", None),
                str(exc),
                exc_info=True,
            )
            try:
                self.update(segment, status="error")
            except Exception:
                logger.warning("更新 segment 状态为 error 失败", exc_info=True)

    @staticmethod
    def _split_document(content: str, chunk_size: int = 500) -> list[str]:
        if not content:
            return []
        paragraphs = [p.strip() for p in content.split("\n\n") if p.strip()]
        if not paragraphs:
            paragraphs = [content.strip()]
        segments: list[str] = []
        current_chunk = ""
        for para in paragraphs:
            if len(current_chunk) + len(para) > chunk_size and current_chunk:
                segments.append(current_chunk)
                current_chunk = para
            else:
                current_chunk = f"{current_chunk}\n\n{para}" if current_chunk else para
        if current_chunk:
            segments.append(current_chunk)
        return segments

    @staticmethod
    def _can_bind_base(account: Account, knowledge_base: KnowledgeBase) -> bool:
        return (
            knowledge_base.knowledge_scope == KnowledgeScope.USER_CONTENT.value
            and knowledge_base.owner_account_id == account.id
        )
