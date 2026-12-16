"""系统资源回收站 - 各资源类型的快照/物理删除/恢复/销毁处理器。

统一约定：
- snapshot_resource: 删除前把资源完整数据（主记录 + 关联子记录）转成可 JSON 序列化的快照
- physical_delete_resource: 真正删除原表记录（含关联子表）
- restore_resource: 根据快照重建原表记录（固定原主键 ID）
- purge_resource: 到期彻底销毁时的收尾清理（存储文件/向量残留）

所有函数均为纯 DB 操作，不依赖各业务 Service，避免循环依赖。
"""
from __future__ import annotations

import logging
from datetime import datetime, date, timezone
from typing import Any

from sqlalchemy import inspect

from internal.exception import FailException
from internal.extension.database_extension import db
from internal.model import (
    Account,
    AccountOAuth,
    AccountSession,
    AccountStorageUsage,
    AdminUser,
    ApiKey,
    App,
    AppConfig,
    AppConfigVersion,
    AppTag,
    ApiTool,
    ApiToolProvider,
    AuditLog,
    AutoRenewal,
    BalanceAccount,
    BalanceTransaction,
    Conversation,
    ConversationVariable,
    CreditAccount,
    CreditTransaction,
    DesktopDevice,
    DistributionRelation,
    ExternalDataSource,
    FileCenterEntry,
    KnowledgeBase,
    KnowledgeBaseTag,
    KnowledgeDocument,
    KnowledgeDocumentTag,
    KnowledgePartition,
    KnowledgeSegment,
    McpProvider,
    McpTool,
    Membership,
    Message,
    MessageAgentThought,
    PurchaseOrder,
    ReferralCode,
    ReturnRequest,
    RoutingLog,
    ScheduleTask,
    ScheduleTaskRun,
    SkillPackage,
    SkillPackageVersion,
    Tag,
    ToolConfirmation,
    UploadFile,
    UserMemory,
    VideoVisualEmbedding,
    WithdrawalRequest,
    Workflow,
    WorkflowTag,
    WorkflowVersion,
)
from internal.service.file_center_paths import (
    build_parent_path_names as _build_parent_path_names,
)
from internal.service.file_center_paths import (
    delete_entries_by_upload_file as _delete_entries_by_upload_file,
)
from internal.service.file_center_paths import ensure_path as _ensure_path

logger = logging.getLogger(__name__)


def _utcnow_naive() -> datetime:
    """当前 UTC 时间（去掉 tzinfo，与库内 DateTime 列的 naive 约定一致）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# 通用：基于 ORM 模型 + 子表配置的快照/恢复/删除
# ---------------------------------------------------------------------------
# 主表 → 关联子表配置：(Model, 外键列名)
_CHILD_TABLES: dict[str, list[tuple[Any, str]]] = {
    "app": [(AppConfig, "app_id"), (AppConfigVersion, "app_id")],
    "workflow": [(WorkflowVersion, "workflow_id")],
    "skill": [(SkillPackageVersion, "skill_package_id")],
    "mcp": [(McpTool, "provider_id")],
    "api_tool": [(ApiTool, "provider_id")],
}


def _main_model(resource_type: str):
    return {
        "app": App,
        "workflow": Workflow,
        "skill": SkillPackage,
        "mcp": McpProvider,
        "api_tool": ApiToolProvider,
    }[resource_type]


def _row_to_dict(row) -> dict[str, Any]:
    """把 ORM 行转成普通 dict（UUID/datetime 转字符串，JSONB 原样）。

    使用 column_attrs（Python 属性名，如 metadata_），避免列名/属性名
    不一致（metadata_ ↔ metadata）导致命中 ORM 类的 MetaData 类属性。
    """
    result = {}
    for col_attr in inspect(type(row)).mapper.column_attrs:
        key = col_attr.key
        value = getattr(row, key)
        if value is None:
            result[key] = None
        elif isinstance(value, (datetime, date)):
            result[key] = value.isoformat()
        elif hasattr(value, "tolist"):
            # numpy ndarray（pgvector 的 embedding 列）：JSONB 不接受 ndarray，
            # 不转 list 会让**所有带向量的记忆**入回收站时报
            # `Object of type ndarray is not JSON serializable` → 用户点了删除
            # 却删不掉（2026-11-08 实测：21 条清理里 7 条因此失败）。
            result[key] = value.tolist()
        elif hasattr(value, "hex"):  # UUID
            result[key] = str(value)
        else:
            result[key] = value
    return result


def _apply_column_value(model, row, col_name: str, value: Any) -> None:
    """把快照值写回 ORM 行（自动按列类型转换）。

    col_name 为快照 key（Python 属性名）。
    """
    if value is None:
        setattr(row, col_name, None)
        return
    col = inspect(model).columns.get(col_name)
    col_type = str(col.type).lower() if col is not None else ""
    if "datetime" in col_type and isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            pass
    setattr(row, col_name, value)


def snapshot_generic(resource_type: str, resource_id) -> dict[str, Any] | None:
    """通用快照：主表记录 + 关联子表记录。"""
    model = _main_model(resource_type)
    main = db.session.query(model).filter(model.id == resource_id).one_or_none()
    if main is None:
        return None
    snapshot: dict[str, Any] = {"main": _row_to_dict(main), "children": {}}
    for child_model, fk in _CHILD_TABLES.get(resource_type, []):
        rows = db.session.query(child_model).filter(
            getattr(child_model, fk) == resource_id,
        ).all()
        snapshot["children"][child_model.__tablename__] = [_row_to_dict(r) for r in rows]
    return snapshot


def physical_delete_generic(resource_type: str, resource_id) -> None:
    """通用物理删除：先删关联子表，再删主记录。"""
    model = _main_model(resource_type)
    for child_model, fk in _CHILD_TABLES.get(resource_type, []):
        db.session.query(child_model).filter(
            getattr(child_model, fk) == resource_id,
        ).delete(synchronize_session=False)
    db.session.query(model).filter(model.id == resource_id).delete(synchronize_session=False)


def restore_generic(resource_type: str, snapshot: dict[str, Any]) -> bool:
    """通用恢复：按快照重建主记录 + 关联子表（固定原主键）。"""
    model = _main_model(resource_type)
    main_data = snapshot.get("main") or {}
    if not main_data or not main_data.get("id"):
        return False
    if db.session.query(model).filter(model.id == main_data["id"]).one_or_none() is not None:
        return False  # 已被其他方式恢复
    main = model()
    for col_name, value in main_data.items():
        _apply_column_value(model, main, col_name, value)
    db.session.add(main)
    db.session.flush()
    for table_name, rows in (snapshot.get("children") or {}).items():
        child_model = next(
            (m for m, _ in _CHILD_TABLES.get(resource_type, []) if m.__tablename__ == table_name),
            None,
        )
        if child_model is None:
            continue
        for row_data in rows:
            child = child_model()
            for col_name, value in row_data.items():
                _apply_column_value(child_model, child, col_name, value)
            db.session.add(child)
    return True


# ---------------------------------------------------------------------------
# knowledge_base：特殊处理（含文档/分段/向量）
# ---------------------------------------------------------------------------
def _referenced_upload_file_ids(
    upload_file_ids: list,
    *,
    exclude_document_id=None,
    exclude_base_id=None,
) -> set:
    """统一查询物理文件是否仍被文件中心（当前/原始快照）或知识文档引用。"""
    ids = [item for item in upload_file_ids if item is not None]
    if not ids:
        return set()
    from internal.service.upload_file_service import referenced_upload_file_ids

    referenced_keys = referenced_upload_file_ids(
        ids,
        session=db.session,
        exclude_knowledge_document_ids=(
            [exclude_document_id] if exclude_document_id is not None else None
        ),
        exclude_knowledge_base_ids=(
            [exclude_base_id] if exclude_base_id is not None else None
        ),
    )
    by_key = {str(item): item for item in ids}
    return {by_key[key] for key in referenced_keys if key in by_key}


def _frame_key_referenced_elsewhere(
    frame_key: str,
    *,
    exclude_document_id=None,
    exclude_knowledge_base_id=None,
) -> bool:
    """帧文件是否仍被其他文档的分段引用（跨知识库解析复用时共享同一帧）。"""
    if not frame_key:
        return False
    query = db.session.query(KnowledgeSegment.id).filter(
        KnowledgeSegment.metadata_["frame_url"].astext == str(frame_key)
    )
    if exclude_document_id is not None:
        query = query.filter(KnowledgeSegment.knowledge_document_id != exclude_document_id)
    if exclude_knowledge_base_id is not None:
        query = query.filter(KnowledgeSegment.knowledge_base_id != exclude_knowledge_base_id)
    return query.first() is not None


def _upload_file_target_referenced(
    data: dict[str, Any], *, include_file_center: bool = True
) -> bool:
    """回收站销毁前复查：该物理文件是否仍被整理记录/知识文档引用。"""
    upload_file_id = data.get("id")
    if upload_file_id is None:
        return False
    from internal.service.upload_file_service import collect_upload_file_references

    info = collect_upload_file_references(
        [upload_file_id], session=db.session
    ).get(str(upload_file_id), {})
    if info.get("knowledge_documents"):
        return True
    return bool(include_file_center and info.get("file_center_entries"))


def snapshot_knowledge_base(resource_id) -> dict[str, Any] | None:
    base = db.session.query(KnowledgeBase).filter(KnowledgeBase.id == resource_id).one_or_none()
    if base is None:
        return None
    snapshot: dict[str, Any] = {
        "main": _row_to_dict(base),
        "documents": [],
        "partitions": [
            _row_to_dict(row)
            for row in db.session.query(KnowledgePartition)
            .filter(KnowledgePartition.knowledge_base_id == resource_id)
            .order_by(KnowledgePartition.sort_order.asc(), KnowledgePartition.created_at.asc())
            .all()
        ],
        "base_tags": [
            _row_to_dict(row)
            for row in db.session.query(KnowledgeBaseTag)
            .filter(KnowledgeBaseTag.knowledge_base_id == resource_id)
            .all()
        ],
    }
    docs = (
        db.session.query(KnowledgeDocument)
        .filter(KnowledgeDocument.knowledge_base_id == resource_id)
        .all()
    )
    for doc in docs:
        doc_data = _row_to_dict(doc)
        doc_data["_tags"] = [
            _row_to_dict(row)
            for row in db.session.query(KnowledgeDocumentTag)
            .filter(KnowledgeDocumentTag.knowledge_document_id == doc.id)
            .all()
        ]
        segments = (
            db.session.query(KnowledgeSegment)
            .filter(KnowledgeSegment.knowledge_document_id == doc.id)
            .order_by(KnowledgeSegment.position.asc())
            .all()
        )
        doc_data["_segments"] = [_row_to_dict(s) for s in segments]
        upload_file = None
        if getattr(doc, "upload_file_id", None) is not None:
            upload_file = (
                db.session.query(UploadFile)
                .filter(UploadFile.id == doc.upload_file_id)
                .one_or_none()
            )
        doc_data["_upload_file"] = _row_to_dict(upload_file) if upload_file is not None else None
        # 帧文件与文档主文件是两批独立记录，整库销毁时同样必须清理并释放配额
        doc_data["_frames"] = _collect_document_frame_files(segments)
        snapshot["documents"].append(doc_data)
    return snapshot


def physical_delete_knowledge_base(resource_id) -> None:
    """物理删除知识库：清向量 + 删分段/文档/上传文件记录/主记录。"""
    segments = (
        db.session.query(KnowledgeSegment)
        .filter(KnowledgeSegment.knowledge_base_id == resource_id)
        .all()
    )
    for segment in segments:
        try:
            _get_knowledge_vector_service().remove_segment(segment)
        except Exception as exc:
            logger.warning("清理知识库向量失败 segment=%s: %s", segment.id, exc)
    docs = (
        db.session.query(KnowledgeDocument)
        .filter(KnowledgeDocument.knowledge_base_id == resource_id)
        .all()
    )
    upload_file_ids = [d.upload_file_id for d in docs if getattr(d, "upload_file_id", None) is not None]
    referenced_ids = _referenced_upload_file_ids(
        upload_file_ids, exclude_base_id=resource_id
    )
    deletable_upload_ids = [
        item for item in upload_file_ids if item not in referenced_ids
    ]
    frame_ids = [
        frame.get("id")
        for frame in _collect_document_frame_files(segments)
        if frame.get("id") is not None
        and not _frame_key_referenced_elsewhere(
            str(frame.get("key") or ""), exclude_knowledge_base_id=resource_id
        )
    ]
    db.session.query(KnowledgeSegment).filter(
        KnowledgeSegment.knowledge_base_id == resource_id,
    ).delete(synchronize_session=False)
    db.session.query(KnowledgeDocument).filter(
        KnowledgeDocument.knowledge_base_id == resource_id,
    ).delete(synchronize_session=False)
    if deletable_upload_ids:
        db.session.query(UploadFile).filter(
            UploadFile.id.in_(deletable_upload_ids),
        ).delete(synchronize_session=False)
    if frame_ids:
        # 帧 UploadFile 记录独立于主文件；不删会成为永久孤儿记录（与单文档删除对齐）
        db.session.query(UploadFile).filter(
            UploadFile.id.in_(frame_ids),
        ).delete(synchronize_session=False)
    db.session.query(KnowledgePartition).filter(
        KnowledgePartition.knowledge_base_id == resource_id,
    ).delete(synchronize_session=False)
    db.session.query(KnowledgeBaseTag).filter(
        KnowledgeBaseTag.knowledge_base_id == resource_id,
    ).delete(synchronize_session=False)
    db.session.query(KnowledgeDocumentTag).filter(
        KnowledgeDocumentTag.knowledge_document_id.in_(
            [doc.id for doc in docs]
        )
    ).delete(synchronize_session=False)
    db.session.query(KnowledgeBase).filter(
        KnowledgeBase.id == resource_id,
    ).delete(synchronize_session=False)


def restore_knowledge_base(snapshot: dict[str, Any]) -> bool:
    main_data = snapshot.get("main") or {}
    if not main_data or not main_data.get("id"):
        return False
    if db.session.query(KnowledgeBase).filter(KnowledgeBase.id == main_data["id"]).one_or_none() is not None:
        return False
    base = KnowledgeBase()
    for col_name, value in main_data.items():
        _apply_column_value(KnowledgeBase, base, col_name, value)
    db.session.add(base)
    db.session.flush()
    # 分区必须先于文档恢复（文档 partition_id 外键指向分区）；父分区先于子分区。
    partitions = sorted(
        snapshot.get("partitions") or [],
        key=lambda item: 0 if not item.get("parent_id") else 1,
    )
    for part_data in partitions:
        if part_data.get("id") is None:
            continue
        if db.session.query(KnowledgePartition).filter(
            KnowledgePartition.id == part_data["id"],
        ).one_or_none() is not None:
            continue
        part = KnowledgePartition()
        for col_name, value in part_data.items():
            _apply_column_value(KnowledgePartition, part, col_name, value)
        db.session.add(part)
        db.session.flush()
    for tag_data in snapshot.get("base_tags") or []:
        if tag_data.get("id") is None:
            continue
        if db.session.query(KnowledgeBaseTag).filter(
            KnowledgeBaseTag.id == tag_data["id"],
        ).one_or_none() is not None:
            continue
        link = KnowledgeBaseTag()
        for col_name, value in tag_data.items():
            _apply_column_value(KnowledgeBaseTag, link, col_name, value)
        db.session.add(link)
    for doc_data in snapshot.get("documents") or []:
        segments = doc_data.pop("_segments", [])
        tags = doc_data.pop("_tags", [])
        upload_file_data = doc_data.pop("_upload_file", None) or {}
        frames = doc_data.pop("_frames", None) or []
        if upload_file_data.get("id") is not None and db.session.query(UploadFile).filter(
            UploadFile.id == upload_file_data["id"],
        ).one_or_none() is None:
            upload_file = UploadFile()
            for col_name, value in upload_file_data.items():
                _apply_column_value(UploadFile, upload_file, col_name, value)
            db.session.add(upload_file)
            db.session.flush()
        # 帧记录与主文件记录必须同样重建（物理删除时二者一并删除），
        # 否则恢复后再次删除会采不到帧记录 -> purge 少释放这部分配额。
        _restore_frame_records(frames)
        doc = KnowledgeDocument()
        for col_name, value in doc_data.items():
            _apply_column_value(KnowledgeDocument, doc, col_name, value)
        db.session.add(doc)
        db.session.flush()
        for tag_data in tags:
            if tag_data.get("id") is None:
                continue
            if db.session.query(KnowledgeDocumentTag).filter(
                KnowledgeDocumentTag.id == tag_data["id"],
            ).one_or_none() is not None:
                continue
            link = KnowledgeDocumentTag()
            for col_name, value in tag_data.items():
                _apply_column_value(KnowledgeDocumentTag, link, col_name, value)
            db.session.add(link)
        for seg_data in segments:
            seg = KnowledgeSegment()
            for col_name, value in seg_data.items():
                _apply_column_value(KnowledgeSegment, seg, col_name, value)
            db.session.add(seg)
    return True


# ---------------------------------------------------------------------------
# system_prompt：系统内置提示词（存于「系统提示词库」知识库的文档）
# ---------------------------------------------------------------------------
def _system_prompt_base():
    return (
        db.session.query(KnowledgeBase)
        .filter(KnowledgeBase.name == "系统提示词库")
        .first()
    )


def _find_system_prompt_doc(prompt_key: str):
    base = _system_prompt_base()
    if base is None:
        return None
    return (
        db.session.query(KnowledgeDocument)
        .filter(
            KnowledgeDocument.knowledge_base_id == base.id,
            KnowledgeDocument.name == prompt_key,
        )
        .first()
    )


def snapshot_system_prompt(prompt_key: str) -> dict[str, Any] | None:
    doc = _find_system_prompt_doc(prompt_key)
    if doc is None:
        return None
    segments = (
        db.session.query(KnowledgeSegment)
        .filter(KnowledgeSegment.knowledge_document_id == doc.id)
        .all()
    )
    return {
        "prompt_key": prompt_key,
        "document": _row_to_dict(doc),
        "segments": [_row_to_dict(s) for s in segments],
    }


def physical_delete_system_prompt(prompt_key: str) -> None:
    doc = _find_system_prompt_doc(prompt_key)
    if doc is None:
        return
    segments = (
        db.session.query(KnowledgeSegment)
        .filter(KnowledgeSegment.knowledge_document_id == doc.id)
        .all()
    )
    for segment in segments:
        try:
            _get_knowledge_vector_service().remove_segment(segment)
        except Exception as exc:
            logger.warning("清理提示词向量失败 segment=%s: %s", segment.id, exc)
    db.session.query(KnowledgeSegment).filter(
        KnowledgeSegment.knowledge_document_id == doc.id,
    ).delete(synchronize_session=False)
    db.session.query(KnowledgeDocument).filter(
        KnowledgeDocument.id == doc.id,
    ).delete(synchronize_session=False)


def restore_system_prompt(snapshot: dict[str, Any]) -> bool:
    doc_data = snapshot.get("document") or {}
    if not doc_data.get("id"):
        return False
    if db.session.query(KnowledgeDocument).filter(
        KnowledgeDocument.id == doc_data["id"],
    ).one_or_none() is not None:
        return False
    base = _system_prompt_base()
    if base is None:
        logger.warning("恢复系统提示词失败：系统提示词库不存在")
        return False
    doc = KnowledgeDocument()
    for col_name, value in doc_data.items():
        _apply_column_value(KnowledgeDocument, doc, col_name, value)
    db.session.add(doc)
    db.session.flush()
    for seg_data in snapshot.get("segments") or []:
        seg = KnowledgeSegment()
        for col_name, value in seg_data.items():
            _apply_column_value(KnowledgeSegment, seg, col_name, value)
        db.session.add(seg)
    return True


def _collect_document_frame_files(segments: list) -> list[dict[str, Any]]:
    """采集视频帧片段的 UploadFile 记录，供销毁时清理与释放配额。

    帧文件是独立于文档主文件的 upload_file 记录（`_persist_frame` 创建），
    不采集则销毁时既不删文件也不释放配额——帧已计配额，会变成配额泄漏。

    按 key 去重：历史缺陷曾让同一帧留下两条同 key 记录，若不去重，purge 会对
    同一份字节 `release_usage` 两次，把配额多还给用户。根因已修，此处为存量
    数据与未来回归的防御。
    """
    keys: list[str] = []
    for segment in segments or []:
        metadata = getattr(segment, "metadata_", None) or {}
        frame_url = str(metadata.get("frame_url") or "").strip()
        if frame_url and frame_url not in keys:
            keys.append(frame_url)
    if not keys:
        return []
    rows = (
        db.session.query(UploadFile)
        .filter(UploadFile.key.in_(keys))
        .all()
    )
    frames: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        data = _row_to_dict(row)
        key = data.get("key")
        if not key or key in seen:
            continue
        seen.add(key)
        frames.append(data)
    return frames


def snapshot_knowledge_document(resource_id) -> dict[str, Any] | None:
    """快照知识库文档：文档主体 + 分段 + 关联的上传文件记录。"""
    doc = (
        db.session.query(KnowledgeDocument)
        .filter(KnowledgeDocument.id == resource_id)
        .one_or_none()
    )
    if doc is None:
        return None
    segments = (
        db.session.query(KnowledgeSegment)
        .filter(KnowledgeSegment.knowledge_document_id == doc.id)
        .order_by(KnowledgeSegment.position.asc())
        .all()
    )
    upload_file = None
    if getattr(doc, "upload_file_id", None) is not None:
        upload_file = (
            db.session.query(UploadFile)
            .filter(UploadFile.id == doc.upload_file_id)
            .one_or_none()
        )
    return {
        "main": _row_to_dict(doc),
        "segments": [_row_to_dict(s) for s in segments],
        "upload_file": _row_to_dict(upload_file) if upload_file is not None else None,
        # 帧文件独立于主文件：不采集则销毁时既不删文件也不释放配额
        "frames": _collect_document_frame_files(segments),
    }


def physical_delete_knowledge_document(resource_id) -> None:
    """物理删除文档：清向量 + 删分段/文档记录 + 删除上传文件记录。

    底层存储对象保留到留存期结束，由 purge_knowledge_document 统一销毁，
    从而支持回收站「恢复」时仍可找回完整文件。
    """
    doc = (
        db.session.query(KnowledgeDocument)
        .filter(KnowledgeDocument.id == resource_id)
        .one_or_none()
    )
    if doc is None:
        return
    segments = (
        db.session.query(KnowledgeSegment)
        .filter(KnowledgeSegment.knowledge_document_id == doc.id)
        .all()
    )
    for segment in segments:
        try:
            _get_knowledge_vector_service().remove_segment(segment)
        except Exception as exc:
            logger.warning("清理文档向量失败 segment=%s: %s", segment.id, exc)
    upload_file_id = getattr(doc, "upload_file_id", None)
    frame_keys = [
        str((getattr(s, "metadata_", None) or {}).get("frame_url") or "").strip()
        for s in segments
    ]
    frame_keys = [key for key in frame_keys if key]
    deletable_frame_keys = [
        key
        for key in frame_keys
        if not _frame_key_referenced_elsewhere(key, exclude_document_id=doc.id)
    ]
    db.session.query(KnowledgeSegment).filter(
        KnowledgeSegment.knowledge_document_id == doc.id,
    ).delete(synchronize_session=False)
    db.session.query(KnowledgeDocument).filter(
        KnowledgeDocument.id == doc.id,
    ).delete(synchronize_session=False)
    if upload_file_id is not None:
        referenced_ids = _referenced_upload_file_ids(
            [upload_file_id], exclude_document_id=doc.id
        )
        if upload_file_id not in referenced_ids:
            db.session.query(UploadFile).filter(
                UploadFile.id == upload_file_id,
            ).delete(synchronize_session=False)
    # 帧 UploadFile 记录独立于主文件，不删会成为永久孤儿记录
    # （无任何入口再引用它们，既占记录也无法在 purge 阶段被找到）。
    if deletable_frame_keys:
        db.session.query(UploadFile).filter(
            UploadFile.key.in_(deletable_frame_keys),
        ).delete(synchronize_session=False)


def restore_knowledge_document(snapshot: dict[str, Any]) -> bool:
    """恢复文档：重建上传文件记录 + 文档主体 + 分段（底层文件留存期内仍存在）。"""
    main_data = snapshot.get("main") or {}
    if not main_data.get("id"):
        return False
    if db.session.query(KnowledgeDocument).filter(
        KnowledgeDocument.id == main_data["id"],
    ).one_or_none() is not None:
        return False
    upload_file_data = snapshot.get("upload_file") or {}
    if upload_file_data.get("id") is not None and db.session.query(UploadFile).filter(
        UploadFile.id == upload_file_data["id"],
    ).one_or_none() is None:
        upload_file = UploadFile()
        for col_name, value in upload_file_data.items():
            _apply_column_value(UploadFile, upload_file, col_name, value)
        db.session.add(upload_file)
        db.session.flush()
    # 帧记录与主文件记录必须同样重建：物理删除时二者一并删除，若此处不重建，
    # 恢复后再次删除会采不到帧记录 -> purge 少释放这部分配额（欠释放）。
    _restore_frame_records(snapshot.get("frames") or [])
    doc = KnowledgeDocument()
    for col_name, value in main_data.items():
        _apply_column_value(KnowledgeDocument, doc, col_name, value)
    db.session.add(doc)
    db.session.flush()
    for seg_data in snapshot.get("segments") or []:
        seg = KnowledgeSegment()
        for col_name, value in seg_data.items():
            _apply_column_value(KnowledgeSegment, seg, col_name, value)
        db.session.add(seg)
    return True


def _restore_frame_records(frames: list[dict[str, Any]]) -> None:
    """按快照重建帧 UploadFile 记录（已存在同 id 记录则跳过）。"""
    for frame_data in frames:
        frame_id = frame_data.get("id")
        if frame_id is None:
            continue
        if db.session.query(UploadFile).filter(UploadFile.id == frame_id).one_or_none() is not None:
            continue
        record = UploadFile()
        for col_name, value in frame_data.items():
            _apply_column_value(UploadFile, record, col_name, value)
        db.session.add(record)
    db.session.flush()


def _get_storage_quota_service():
    """经 DI 容器获取存储配额服务（延迟获取，避免循环依赖）。"""
    from app.http.module import injector
    from internal.service.storage_quota_service import StorageQuotaService

    return injector.get(StorageQuotaService)


def _release_storage_quota(upload_file_data: dict[str, Any]) -> None:
    """物理销毁后释放账号存储配额；字段缺失时跳过（老快照兼容）。

    释放必须在底层对象删除**之后**调用：回收站留存期内底层文件仍占用存储，
    只有物理销毁才真正释放。释放失败只记 warning 而**不**向上抛——purge 的异常
    语义是"底层对象删除失败，需重试"，配额释放失败若抛出会导致重复销毁。
    """
    account_id = upload_file_data.get("account_id")
    size = upload_file_data.get("size") or 0
    if not account_id or not size:
        return
    try:
        quota_service = _get_storage_quota_service()
        quota_service.release_usage(account_id, int(size))
    except Exception:
        logger.warning(
            "释放存储配额失败 account_id=%s size=%s", account_id, size, exc_info=True
        )


def _purge_storage_targets(targets: list[dict[str, Any]], log_label: str) -> None:
    """先删除全部底层对象，再统一释放配额；按对象 key 去重。

    **顺序是重试安全的必要条件**：`purge_expired` 在 purge 抛异常时保持条目
    pending 并重试。若「边删边释放」，删到一半失败时前面的配额已释放，重试会
    把同一份字节再释放一次（配额多还）。因此删除阶段要么全部成功、要么抛出，
    配额只在删除全部成功后才释放。

    去重同样必要：快照可能来自旧版本或历史缺陷（同一 key 两条记录），
    重复释放会把配额多还给用户。
    """
    from internal.service.storage.storage_migration_service import _delete_object

    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    for data in targets:
        key = data.get("key")
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(data)

    for data in unique:
        backend = (data.get("storage_backend") or "local").strip() or "local"
        if backend == "desktop_local":
            # 本地知识库：文件在用户电脑上 → 经设备通道移入**本机回收站**（可恢复），
            # 不走对象存储删除。桌面离线时抛错保持 pending（与"对象删除失败需重试"同语义）。
            from internal.service.local_kb_storage_service import delete_local_kb_file

            result = delete_local_kb_file(
                account_id=data.get("account_id"),
                path=str(data.get("key") or ""),
                device_id=str(data.get("device_id") or ""),
                root=str(data.get("local_root") or ""),
            )
            if not result.get("ok"):
                raise FailException(
                    f"销毁本地文件失败（{result.get('error') or '未知原因'}）："
                    "该文件在你的电脑上，需桌面客户端在线才能删除"
                )
            logger.info(
                "回收站销毁%s本地文件（已移入本机回收站）path=%s", log_label, data.get("key")
            )
            continue
        _delete_object(backend, data["key"])
        logger.info("回收站销毁%s存储文件 key=%s backend=%s", log_label, data["key"], backend)

    for data in unique:
        backend = (data.get("storage_backend") or "").strip()
        if backend == "desktop_local":
            # 本地文件**从未计入云端配额**（登记时不上传、不 consume）→ 销毁时不得释放，
            # 否则会把账号已用容量算少（配额统计被破坏）。
            continue
        _release_storage_quota(data)


def purge_knowledge_document(snapshot: dict[str, Any]) -> None:
    """留存期结束彻底销毁：删除底层存储对象（local 物理文件 / COS、OSS 对象）。

    删除失败向上抛异常：由 ``purge_expired`` 捕获后保持 pending 待重试，
    避免"状态已销毁但实际文件仍在"。

    除主文件外，**必须一并清理帧文件并释放其配额**：帧经由存储代理计入配额，
    只删主文件会导致用户删除素材后帧仍占额（配额泄漏）。
    """
    upload_file_data = dict(snapshot.get("upload_file") or {})
    main_data = snapshot.get("main") or {}
    metadata = main_data.get("metadata_") or main_data.get("metadata") or {}
    if upload_file_data:
        # 本机库自定义根目录：删除时必须以库根做越界校验，否则必然
        # path_outside_local_kb_root（2026-10-21 修复）
        upload_file_data["local_root"] = str(metadata.get("local_root") or "")
    targets = []
    if upload_file_data.get("key") and not _upload_file_target_referenced(upload_file_data):
        targets.append(upload_file_data)
    targets.extend(
        frame
        for frame in (snapshot.get("frames") or [])
        if not _upload_file_target_referenced(frame)
        and not _frame_key_referenced_elsewhere(str(frame.get("key") or ""))
    )
    _purge_storage_targets(targets, "文档")


def purge_knowledge_base(snapshot: dict[str, Any]) -> None:
    """留存期结束彻底销毁知识库关联的底层存储对象（失败向上抛）。

    每个文档除主文件外，**还必须一并清理其帧文件并释放配额**（与
    `purge_knowledge_document` 同理，帧已计配额，不释放即配额泄漏）。

    **汇总全部文档的目标后一次性处理**：若逐文档调用，删到第 N 个文档失败时
    前面文档的配额已释放，重试会重复释放（配额多还）。
    """
    targets: list[dict[str, Any]] = []
    for doc_data in snapshot.get("documents") or []:
        upload_file_data = dict(doc_data.get("_upload_file") or {})
        metadata = (
            doc_data.get("metadata_")
            or (doc_data.get("_main") or doc_data.get("main") or {}).get("metadata_")
            or (doc_data.get("_main") or doc_data.get("main") or {}).get("metadata")
            or {}
        )
        if upload_file_data:
            upload_file_data["local_root"] = str(metadata.get("local_root") or "")
        if upload_file_data.get("key") and not _upload_file_target_referenced(upload_file_data):
            targets.append(upload_file_data)
        targets.extend(
            frame
            for frame in (doc_data.get("_frames") or [])
            if not _upload_file_target_referenced(frame)
            and not _frame_key_referenced_elsewhere(str(frame.get("key") or ""))
        )
    _purge_storage_targets(targets, "知识库")


def snapshot_upload_file(resource_id) -> dict[str, Any] | None:
    """快照单个上传文件记录（底层对象在留存期内保留），并记录文件中心路径。"""
    upload_file = (
        db.session.query(UploadFile)
        .filter(UploadFile.id == resource_id)
        .one_or_none()
    )
    if upload_file is None:
        return None
    snapshot: dict[str, Any] = {"main": _row_to_dict(upload_file)}
    entry = (
        db.session.query(FileCenterEntry)
        .filter(FileCenterEntry.upload_file_id == resource_id)
        .one_or_none()
    )
    if entry is not None:
        snapshot["file_center"] = {
            "account_id": str(entry.account_id),
            "parent_path": _build_parent_path_names(entry),
            "name": entry.name,
            "source": entry.source,
            "origin": entry.origin,
        }
    return snapshot


def physical_delete_upload_file(resource_id) -> None:
    """删除上传文件记录，底层对象保留到留存期结束。"""
    db.session.query(UploadFile).filter(
        UploadFile.id == resource_id,
    ).delete(synchronize_session=False)


def restore_upload_file(snapshot: dict[str, Any]) -> bool:
    """按快照重建上传文件记录，并按记录的文件中心路径重建节点。"""
    main_data = snapshot.get("main") or {}
    if not main_data.get("id"):
        return False
    if db.session.query(UploadFile).filter(
        UploadFile.id == main_data["id"],
    ).one_or_none() is not None:
        return False
    upload_file = UploadFile()
    for col_name, value in main_data.items():
        _apply_column_value(UploadFile, upload_file, col_name, value)
    db.session.add(upload_file)
    db.session.flush()

    fc = snapshot.get("file_center")
    if isinstance(fc, dict) and fc.get("account_id"):
        parent_id = _ensure_path(fc["account_id"], list(fc.get("parent_path") or []))
        db.session.add(
            FileCenterEntry(
                account_id=fc["account_id"],
                parent_id=parent_id,
                name=fc.get("name") or main_data.get("name") or "未命名",
                is_folder=False,
                upload_file_id=main_data["id"],
                source=fc.get("source") or "upload",
                origin=fc.get("origin"),
            )
        )
    return True


def purge_upload_file(snapshot: dict[str, Any]) -> None:
    """留存期结束彻底销毁上传文件的底层存储对象（失败向上抛），并清理文件中心残留节点。"""
    main_data = snapshot.get("main") or {}
    key = main_data.get("key")
    if _upload_file_target_referenced(main_data, include_file_center=False):
        logger.info(
            "回收站销毁跳过仍被知识库引用的物理文件 upload_file_id=%s",
            main_data.get("id"),
        )
        return
    if key:
        backend = (main_data.get("storage_backend") or "local").strip() or "local"
        if backend == "desktop_local":
            # 本机文件：移入用户电脑的回收站；它从未计入云端配额，销毁时不得释放。
            from internal.service.local_kb_storage_service import delete_local_kb_file

            result = delete_local_kb_file(
                account_id=main_data.get("account_id"),
                path=str(key),
                device_id=str(main_data.get("device_id") or ""),
            )
            if not result.get("ok"):
                raise FailException(
                    f"销毁本机文件失败（{result.get('error') or '未知原因'}）："
                    "该文件在你的电脑上，需桌面客户端在线才能删除"
                )
            logger.info("回收站销毁本机文件 key=%s backend=desktop_local", key)
        else:
            from internal.service.storage.storage_migration_service import _delete_object
            _delete_object(backend, key)
            _release_storage_quota(main_data)
            logger.info("回收站销毁上传文件 key=%s backend=%s", key, backend)
    if main_data.get("id"):
        _delete_entries_by_upload_file(main_data["id"])


# ---------------------------------------------------------------------------
# os_file：宿主机本机文件（由 OS automation worker 移入宿主机回收站）
# ---------------------------------------------------------------------------
def _worker_recycle_endpoint(account_id: Any = None) -> tuple[str, str]:
    """解析 worker 回收站端点与令牌。

    解析优先级与 4 个 Agent 工具（`os_file_task` / `os_recycle_bin` / `os_snapshot`
    / `computer_action`）**完全一致**，统一走 `resolve_desktop_bridge`：
    1. **按账号动态解析**：`desktop_device` 表中该账号已注册且在线的设备。桌面端
       token 是每次启动随机生成的（`crypto.randomBytes(24)`），只有这条路能拿到；
    2. 静态 `DESKTOP_BRIDGE_URL` / `DESKTOP_BRIDGE_TOKEN` 回退；
    3. 兼容既有部署的 `OS_AUTOMATION_URL` / `OS_AUTOMATION_TOKEN`。

    `OS_AUTOMATION_*` 静态回退统一走 `get_tool_credential`（admin 凭证优先 → env 兜底）：
    此前裸读 env 会让管理员在 `/admin/tools` 为 host_os 配的凭证在这条链路上不生效。
    `DESKTOP_BRIDGE_*` 静态回退已由 `resolve_desktop_bridge` 内部完成，此处不重复。
    """
    from internal.service.desktop_bridge_resolver import resolve_desktop_bridge
    from internal.service.tool_credential_resolver import get_tool_credential

    resolved = resolve_desktop_bridge(account_id, purpose="/recycle")
    if resolved:
        origin, token = resolved
        return origin.rstrip("/") + "/recycle", token

    # 兼容既有部署的 OS_AUTOMATION_* 命名（同一宿主 worker 端点）
    endpoint = get_tool_credential("OS_AUTOMATION_URL")
    token = get_tool_credential("OS_AUTOMATION_TOKEN")
    return endpoint.rstrip("/") + "/recycle" if endpoint else "", token


def _call_worker_recycle(payload: dict[str, Any], account_id: Any = None) -> dict[str, Any]:
    """调用宿主机 OS automation worker 的回收站接口（best-effort）。"""
    import json as _json
    import os as _os
    import urllib.error
    import urllib.request

    from internal.service.desktop_bridge_resolver import DESKTOP_UNAVAILABLE_MESSAGE

    endpoint, token = _worker_recycle_endpoint(account_id)
    if not endpoint or not token:
        return {"ok": False, "error": DESKTOP_UNAVAILABLE_MESSAGE}
    body = _json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read().decode("utf-8", errors="replace")
            return _json.loads(raw)
    except urllib.error.HTTPError as exc:
        try:
            error_payload = _json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            error_payload = {"error": str(exc)}
        return {"ok": False, "error": error_payload.get("error", str(exc))}
    except Exception as exc:
        return {"ok": False, "error": f"调用本机回收站失败: {exc}"}


def restore_os_file(
    snapshot: dict[str, Any],
    *,
    target_path: str = "",
    check_device: bool = False,
    confirm_device_mismatch: bool = False,
    account_id: Any = None,
) -> bool:
    """恢复本机文件：调用 worker 把文件移回原处（或自选目标路径）。

    check_device=True 时要求 worker 校验删除设备与当前设备是否一致：
    不一致且未确认时抛 DeviceMismatchException（由路由转换为 device_mismatch 响应，
    前端提示「这并非本机删除的文件」并提供两种恢复方式）。

    account_id 用于按账号动态解析桌面 bridge；不传则退回静态配置。
    """
    from internal.exception import DeviceMismatchException, ValidateErrorException

    entry_id = str((snapshot or {}).get("entry_id") or "").strip()
    if not entry_id:
        logger.warning("恢复本机文件失败：缺少 entry_id")
        raise ValidateErrorException("恢复本机文件失败：缺少文件标识")
    result = _call_worker_recycle(
        {
            "op": "restore",
            "entry_id": entry_id,
            "target_path": str(target_path or "").strip(),
            "check_device": bool(check_device),
            "confirm_device_mismatch": bool(confirm_device_mismatch),
        },
        account_id=account_id,
    )
    if not result.get("ok"):
        if result.get("code") == "device_mismatch":
            raise DeviceMismatchException(
                recorded_device=result.get("recorded_device") or {},
                current_device=result.get("current_device") or {},
                entry_id=entry_id,
            )
        error = result.get("error") or "恢复本机文件失败：worker 不可用"
        logger.warning("恢复本机文件失败 entry_id=%s: %s", entry_id, error)
        raise ValidateErrorException(f"恢复本机文件失败：{error}")
    return True


def purge_os_file(snapshot: dict[str, Any], *, account_id: Any = None) -> None:
    """本机文件到期销毁：调用 worker 精确清理当前条目（失败向上抛）。

    worker 不可达 / 清理失败时抛异常，由 ``purge_expired`` 捕获后保持
    ``pending`` 待重试，避免"状态已销毁但文件仍在"。

    account_id 用于按账号动态解析桌面 bridge；销毁由定时任务触发时无账号上下文，
    此时退回静态配置（与既有部署保持一致）。
    """
    entry_id = str((snapshot or {}).get("entry_id") or "").strip()
    if not entry_id:
        # 无 entry_id 的 os_file 条目说明快照不完整，拒绝标记销毁
        raise RuntimeError("os_file 快照缺少 entry_id，无法精确销毁")
    # safe_root 为删除时记录的回收站清单基点（manifest 所在根）：worker 的
    # purge 需要以它为根读 <safe_root>/.yujianwo_recycle/manifest.jsonl。
    # 不能把 recycle_root（<safe_root>/.yujianwo_recycle 本身）当 safe_root 传，
    # 否则 worker 会在回收站目录下再套一层 .yujianwo_recycle 找清单而定位失败。
    safe_root = str((snapshot or {}).get("safe_root") or "").strip()
    result = _call_worker_recycle(
        {
            "op": "purge",
            "entry_id": entry_id,
            "safe_root": safe_root or None,
        },
        account_id=account_id,
    )
    if not result.get("ok"):
        raise RuntimeError(f"本机回收站 purge 失败: {result.get('error')}")
    logger.info(
        "回收站销毁本机文件 entry_id=%s original_path=%s",
        entry_id, (snapshot or {}).get("original_path") or "",
    )


# ---------------------------------------------------------------------------
# schedule_task：用户定时任务（物理删除，快照含运行记录）
# ---------------------------------------------------------------------------
def snapshot_schedule_task(resource_id) -> dict[str, Any] | None:
    task = (
        db.session.query(ScheduleTask)
        .filter(ScheduleTask.id == resource_id)
        .one_or_none()
    )
    if task is None:
        return None
    runs = (
        db.session.query(ScheduleTaskRun)
        .filter(ScheduleTaskRun.schedule_task_id == task.id)
        .all()
    )
    return {"main": _row_to_dict(task), "runs": [_row_to_dict(r) for r in runs]}


def physical_delete_schedule_task(resource_id) -> None:
    db.session.query(ScheduleTaskRun).filter(
        ScheduleTaskRun.schedule_task_id == resource_id,
    ).delete(synchronize_session=False)
    db.session.query(ScheduleTask).filter(
        ScheduleTask.id == resource_id,
    ).delete(synchronize_session=False)


def restore_schedule_task(snapshot: dict[str, Any]) -> bool:
    """按快照重建定时任务 + 运行记录（固定原主键）。"""
    main_data = snapshot.get("main") or {}
    if not main_data.get("id"):
        return False
    if db.session.query(ScheduleTask).filter(
        ScheduleTask.id == main_data["id"],
    ).one_or_none() is not None:
        return False
    task = ScheduleTask()
    for col_name, value in main_data.items():
        _apply_column_value(ScheduleTask, task, col_name, value)
    db.session.add(task)
    db.session.flush()
    for run_data in snapshot.get("runs") or []:
        run = ScheduleTaskRun()
        for col_name, value in run_data.items():
            _apply_column_value(ScheduleTaskRun, run, col_name, value)
        db.session.add(run)
    return True


def purge_schedule_task(_snapshot: dict[str, Any]) -> None:
    # 删除时已物理删除任务与运行记录，无残留
    pass


# ---------------------------------------------------------------------------
# external_data_source：用户外部数据源（物理删除，含授权配置快照）
# ---------------------------------------------------------------------------
def snapshot_external_data_source(resource_id) -> dict[str, Any] | None:
    data_source = (
        db.session.query(ExternalDataSource)
        .filter(ExternalDataSource.id == resource_id)
        .one_or_none()
    )
    if data_source is None:
        return None
    return {"main": _row_to_dict(data_source)}


def _get_knowledge_vector_service():
    """经 DI 容器获取向量服务（避免无参构造失败被静默吞掉）。"""
    from app.http.module import injector
    from internal.service.knowledge_vector_service import KnowledgeVectorService

    return injector.get(KnowledgeVectorService)


def _delete_documents_by_source(source_type: str, source_id: str) -> int:
    """按 source_type + source_id 清理同步产物：向量 + 分段 + 文档 + 上传文件。

    复用已有索引 knowledge_document_source_idx；仅清理该数据源自身产物。
    """
    documents = (
        db.session.query(KnowledgeDocument)
        .filter(
            KnowledgeDocument.source_type == source_type,
            KnowledgeDocument.source_id == str(source_id),
        )
        .all()
    )
    vector_service = None
    try:
        vector_service = _get_knowledge_vector_service()
    except Exception as exc:
        logger.warning("获取向量服务失败，跳过向量清理: %s", exc)

    released_by_account: dict[str, int] = {}
    for doc in documents:
        segments = (
            db.session.query(KnowledgeSegment)
            .filter(KnowledgeSegment.knowledge_document_id == doc.id)
            .all()
        )
        owner_id = getattr(doc, "owner_account_id", None)
        if owner_id is not None:
            content_bytes = sum(
                len(str(seg.content or "").encode("utf-8")) for seg in segments
            )
            if content_bytes > 0:
                released_by_account[str(owner_id)] = released_by_account.get(str(owner_id), 0) + content_bytes
        if vector_service is not None:
            for segment in segments:
                try:
                    vector_service.remove_segment(segment)
                except Exception as exc:
                    logger.warning("清理外部数据源向量失败 segment=%s: %s", segment.id, exc)
        db.session.query(KnowledgeSegment).filter(
            KnowledgeSegment.knowledge_document_id == doc.id,
        ).delete(synchronize_session=False)
        upload_file_id = getattr(doc, "upload_file_id", None)
        db.session.query(KnowledgeDocument).filter(
            KnowledgeDocument.id == doc.id,
        ).delete(synchronize_session=False)
        if upload_file_id is not None:
            db.session.query(UploadFile).filter(
                UploadFile.id == upload_file_id,
            ).delete(synchronize_session=False)
    if released_by_account:
        try:
            quota_service = _get_storage_quota_service()
            for owner_id, bytes_delta in released_by_account.items():
                quota_service.release_usage(owner_id, bytes_delta)
        except Exception:
            logger.warning("释放外部数据源同步内容配额失败", exc_info=True)
    return len(documents)


def physical_delete_external_data_source(resource_id) -> None:
    data_source = (
        db.session.query(ExternalDataSource)
        .filter(ExternalDataSource.id == resource_id)
        .one_or_none()
    )
    if data_source is not None:
        # 先清同步产物（文档/分段/向量/上传文件），再删主记录，避免孤儿数据
        _delete_documents_by_source(data_source.source_type, str(data_source.id))
    db.session.query(ExternalDataSource).filter(
        ExternalDataSource.id == resource_id,
    ).delete(synchronize_session=False)


def restore_external_data_source(snapshot: dict[str, Any]) -> bool:
    """按快照重建外部数据源记录（固定原主键）。"""
    main_data = snapshot.get("main") or {}
    if not main_data.get("id"):
        return False
    if db.session.query(ExternalDataSource).filter(
        ExternalDataSource.id == main_data["id"],
    ).one_or_none() is not None:
        return False
    data_source = ExternalDataSource()
    for col_name, value in main_data.items():
        _apply_column_value(ExternalDataSource, data_source, col_name, value)
    db.session.add(data_source)
    return True


def purge_external_data_source(_snapshot: dict[str, Any]) -> None:
    # 删除时已物理删除记录，无残留
    pass


# ---------------------------------------------------------------------------
# conversation：用户会话（软删除模式）
# 删除 = 标记 is_deleted（数据保留） + 入回收站；恢复 = 翻转 is_deleted；
# 留存期到期 purge 时才物理删除消息/思考/变量/会话。
# ---------------------------------------------------------------------------
def snapshot_conversation(resource_id) -> dict[str, Any] | None:
    conversation = (
        db.session.query(Conversation)
        .filter(Conversation.id == resource_id)
        .one_or_none()
    )
    if conversation is None:
        return None
    return {"main": _row_to_dict(conversation)}


def physical_delete_conversation(resource_id) -> None:
    # 软删除模式：会话数据保留（service 删除时已标记 is_deleted），
    # 恢复时翻转标记；到期销毁由 purge_conversation 物理清理。
    pass


def restore_conversation(snapshot: dict[str, Any]) -> bool:
    """恢复会话：翻转 is_deleted（消息/变量数据删除时已保留，随会话一并恢复）。"""
    main_data = snapshot.get("main") or {}
    conversation_id = main_data.get("id")
    if not conversation_id:
        return False
    conversation = (
        db.session.query(Conversation)
        .filter(Conversation.id == conversation_id)
        .one_or_none()
    )
    if conversation is None:
        return False  # 已到期销毁
    if not conversation.is_deleted:
        return False  # 已恢复
    conversation.is_deleted = False
    return True


def purge_conversation(snapshot: dict[str, Any]) -> None:
    """留存期结束彻底销毁会话：删除思考/消息/变量/会话记录。"""
    main_data = snapshot.get("main") or {}
    conversation_id = main_data.get("id")
    if not conversation_id:
        return
    # 先递归清理子会话（任务会话），避免父删子留成孤儿。
    child_ids = [
        row[0]
        for row in db.session.query(Conversation.id)
        .filter(Conversation.parent_conversation_id == conversation_id)
        .all()
    ]
    for child_id in child_ids:
        child_snapshot = snapshot_conversation(child_id)
        if child_snapshot is not None:
            purge_conversation(child_snapshot)
    message_ids = db.session.query(Message.id).filter(
        Message.conversation_id == conversation_id,
    )
    db.session.query(MessageAgentThought).filter(
        MessageAgentThought.message_id.in_(message_ids),
    ).delete(synchronize_session=False)
    db.session.query(Message).filter(
        Message.conversation_id == conversation_id,
    ).delete(synchronize_session=False)
    db.session.query(ConversationVariable).filter(
        ConversationVariable.conversation_id == conversation_id,
    ).delete(synchronize_session=False)
    try:
        from internal.model import ContextArtifact

        db.session.query(ContextArtifact).filter(
            ContextArtifact.conversation_id == conversation_id,
        ).delete(synchronize_session=False)
    except Exception:
        logger.debug("清理会话 artifact 失败", exc_info=True)
    db.session.query(Conversation).filter(
        Conversation.id == conversation_id,
    ).delete(synchronize_session=False)

    # 会话彻底销毁时同步清理 Redis checkpoint，避免孤儿 thread 永久占内存。
    try:
        from internal.core.agent.checkpointer import delete_thread_checkpoints

        delete_thread_checkpoints(f"conv:{conversation_id}")
    except Exception:
        logger.debug("清理会话 checkpoint 失败（靠 TTL 兜底）", exc_info=True)


# ---------------------------------------------------------------------------
# memory：个人记忆（软删除模式，存于 Neo4j + pgvector user_memory 表）
# 删除 = 软删标记 is_active=false（service 已执行）+ 入回收站；恢复 = 翻转
# is_active；留存期到期 purge 时才物理清理（DETACH DELETE + 删除 user_memory 行）。
# ---------------------------------------------------------------------------
def _memory_driver():
    """获取 Neo4j driver（不可用时返回 None，调用方需降级处理）。"""
    try:
        from internal.extension.neo4j_extension import get_driver
        return get_driver()
    except Exception:
        return None


def _memory_row(memory_id):
    """按 memory_id 查找 user_memory 表记录（embedding_node_id 或 id 关联）。

    id 为 UUID 而 memory_id 可能为 Neo4j 节点 ID，分开查询避免混合类型比较异常；
    id 回退查询必须显式捕获非 UUID 字符串，否则 StatementError 会被外层吞掉，
    表现为「按 id 回退永远查不到」。
    """
    row = (
        db.session.query(UserMemory)
        .filter(UserMemory.embedding_node_id == str(memory_id))
        .one_or_none()
    )
    if row is not None:
        return row
    try:
        from uuid import UUID

        return (
            db.session.query(UserMemory)
            .filter(UserMemory.id == UUID(str(memory_id)))
            .one_or_none()
        )
    except (TypeError, ValueError):
        return None


def _memory_neo4j_props(memory_id):
    """读取 Neo4j 记忆节点属性（快照用于恢复时判断与展示）。"""
    driver = _memory_driver()
    if driver is None:
        return None
    try:
        with driver.session() as session:
            result = session.run(
                """
                MATCH (n) WHERE (n:MemoryNode OR n:Episode OR n:Entity OR n:Diary)
                  AND (n.node_id = $memory_id OR n.id = $memory_id)
                RETURN n AS node
                """,
                memory_id=str(memory_id),
            ).single()
            if result is None:
                return None
            node = result.get("node")
            if node is None:
                return None
            props = {}
            for key, value in dict(node).items():
                if value is None:
                    props[key] = None
                elif hasattr(value, "isoformat"):
                    props[key] = value.isoformat()
                elif hasattr(value, "hex"):
                    props[key] = str(value)
                else:
                    props[key] = value
            return props
    except Exception:
        logger.warning("读取记忆节点属性失败 memory=%s", memory_id, exc_info=True)
        return None


def snapshot_memory(resource_id) -> dict[str, Any] | None:
    """快照个人记忆（以图节点 id 为键）。

    - 有 user_memory 投影行：主记录 + 图节点属性；
    - 只有图节点（Entity / Skill 等无投影的记忆）：仍允许入回收站，
      ``main.neo4j_only=True`` 标记为「仅需翻转图节点」，避免软删静默跳过。
    """
    row = _memory_row(resource_id)
    if row is None:
        props = _memory_neo4j_props(resource_id)
        if props is None:
            return None
        return {
            "main": {
                "id": str(resource_id),
                "embedding_node_id": str(props.get("node_id") or resource_id),
                "neo4j_only": True,
            },
            "neo4j": props,
        }
    node_id = row.embedding_node_id or str(resource_id)
    return {
        "main": _row_to_dict(row),
        "neo4j": _memory_neo4j_props(node_id),
    }


def physical_delete_memory(_resource_id) -> None:
    # 软删除模式：user_memory 行与 Neo4j 节点数据保留（service 已标记 is_active=false），
    # 恢复时翻转；到期销毁由 purge_memory 物理清理。
    pass


def restore_memory(snapshot: dict[str, Any]) -> bool:
    """恢复个人记忆：翻转 Neo4j 节点 is_active=true；恢复 user_memory 行状态。

    Neo4j 必须按 **``embedding_node_id``（图节点 id）** 匹配，而不是
    ``main.id``（user_memory.id）——二者是不同的 UUID。历史缺陷：用 main.id
    匹配导致「接口返回 restored、节点仍是 is_active=false」。
    """
    main_data = snapshot.get("main") or {}
    graph_id = str(main_data.get("embedding_node_id") or main_data.get("id") or "")
    if not graph_id:
        return False
    restored = False
    neo4j_only = bool(main_data.get("neo4j_only"))

    # 1. Neo4j 翻转 is_active（同时清掉软删标记）
    driver = _memory_driver()
    if driver is not None:
        try:
            with driver.session() as session:
                result = session.run(
                    """
                    MATCH (n) WHERE (n:MemoryNode OR n:Episode OR n:Entity OR n:Diary)
                      AND (n.node_id = $memory_id OR n.id = $memory_id)
                    SET n.is_active = true,
                        n.status = 'active',
                        n.deleted_at = NULL,
                        n.t_invalidated_at = NULL
                    RETURN count(n) AS cnt
                    """,
                    memory_id=graph_id,
                ).single()
                if result is not None and (result.get("cnt") or 0) > 0:
                    restored = True
        except Exception:
            logger.warning("恢复记忆节点失败 memory=%s", graph_id, exc_info=True)
    else:
        logger.warning("恢复记忆：Neo4j 不可用 memory=%s", graph_id)

    # 2. 恢复 user_memory 行：软删只置 status='deleted'，行通常仍在；缺失时按快照重建
    if neo4j_only:
        return restored
    row_id = main_data.get("id")
    if row_id is None:
        return restored
    try:
        from uuid import UUID

        row = (
            db.session.query(UserMemory)
            .filter(UserMemory.id == UUID(str(row_id)))
            .one_or_none()
        )
    except (TypeError, ValueError):
        row = None
    if row is None:
        row = UserMemory()
        for col_name, value in main_data.items():
            if col_name == "neo4j_only":
                continue
            _apply_column_value(UserMemory, row, col_name, value)
        db.session.add(row)
        restored = True
    else:
        row.status = "active"
        if not row.embedding_node_id:
            row.embedding_node_id = graph_id
        restored = True
    return restored


def purge_memory(snapshot: dict[str, Any]) -> None:
    """留存期结束彻底销毁记忆：删除 user_memory 行 + Neo4j 节点 DETACH DELETE。"""
    main_data = snapshot.get("main") or {}
    graph_id = str(main_data.get("embedding_node_id") or main_data.get("id") or "")
    if not graph_id:
        return
    try:
        row = _memory_row(graph_id)
        if row is None and main_data.get("id") is not None:
            row = _memory_row(main_data["id"])
        if row is not None:
            # 媒体资产（图片详细描述/音频全文/视频时间轴）随记忆一起销毁，
            # 否则留存期到期后仍能被 media_memory_read 读出来。
            try:
                from sqlalchemy import text as _text

                db.session.execute(
                    _text("DELETE FROM memory_media_asset WHERE memory_id = :mid"),
                    {"mid": str(row.id)},
                )
            except Exception:
                logger.warning(
                    "销毁记忆媒体资产失败 memory=%s", graph_id, exc_info=True
                )
            db.session.delete(row)
    except Exception:
        logger.warning("销毁记忆 user_memory 行失败 memory=%s", graph_id, exc_info=True)
    driver = _memory_driver()
    if driver is not None:
        try:
            with driver.session() as session:
                session.run(
                    """
                    MATCH (n) WHERE (n:MemoryNode OR n:Episode OR n:Entity OR n:Diary)
                      AND (n.node_id = $memory_id OR n.id = $memory_id)
                    DETACH DELETE n
                    """,
                    memory_id=graph_id,
                ).consume()
            logger.info("回收站销毁记忆节点 memory=%s", graph_id)
        except Exception:
            logger.warning("销毁记忆节点失败 memory=%s", graph_id, exc_info=True)


# ---------------------------------------------------------------------------
# account：用户账号（锁定模式）
# 删除 = 锁定（status='recycled' + 吊销全部会话），不清任何数据与资产；
# 恢复 = status 回快照原值（资产原样保留）；留存期到期 purge 时全量清空该账号
# 所有资产与附属数据，不留任何孤儿。
# ---------------------------------------------------------------------------
def snapshot_account(resource_id) -> dict[str, Any] | None:
    """快照账号行（含密码等全部字段，保证恢复后仍可登录）。"""
    account = db.session.query(Account).filter(Account.id == resource_id).one_or_none()
    if account is None:
        return None
    return {"main": _row_to_dict(account)}


def physical_delete_account(resource_id) -> None:
    """账号入站 = 锁定：status='recycled' + 吊销全部未撤销会话。

    与其他资源「入站即物理删原表」不同，账号入站**不删行、不清任何数据与资产**：
    账号当即无法登录（登录闸门拦截），但数据、资产、记忆完整保留，留存期内可原样恢复。
    """
    account = db.session.query(Account).filter(Account.id == resource_id).one_or_none()
    if account is None:
        return
    account.status = "recycled"
    now = _utcnow_naive()
    db.session.query(AccountSession).filter(
        AccountSession.account_id == resource_id,
        AccountSession.revoked_at.is_(None),
    ).update({AccountSession.revoked_at: now}, synchronize_session=False)


def restore_account(snapshot: dict[str, Any]) -> bool:
    """恢复账号：把 status 回写为删除前的值（资产未曾清理，无需重建）。"""
    main_data = snapshot.get("main") or {}
    account_id = main_data.get("id")
    if not account_id:
        return False
    account = db.session.query(Account).filter(Account.id == account_id).one_or_none()
    if account is None:
        return False  # 已到期销毁
    account.status = main_data.get("status") or "active"
    return True


def _purge_account_neo4j(account_id) -> None:
    """清理账号在 Neo4j 中的全部记忆图节点（含独占 Skill 与画像节点）。"""
    driver = _memory_driver()
    if driver is None:
        logger.warning("账号销毁：Neo4j 不可用，跳过图节点清理 account=%s", account_id)
        return
    uid = str(account_id)
    try:
        with driver.session() as session:
            session.run(
                """
                MATCH (n)
                WHERE n.user_id = $uid
                  AND (n:MemoryNode OR n:Episode OR n:Entity OR n:SemanticMemory OR n:Community)
                DETACH DELETE n
                """,
                uid=uid,
            ).consume()
            # 独占 Skill（仅归属该账号）物理删除，多账号共享的保留
            skills = session.run(
                "MATCH (s:Skill {user_id: $uid}) WHERE NOT (s:MemoryNode) RETURN s.id AS skill_id",
                uid=uid,
            ).values()
            for (skill_id,) in skills:
                ownership = session.run(
                    "MATCH (s:Skill {id: $skill_id}) RETURN count(s) AS cnt",
                    skill_id=skill_id,
                ).single()
                if ownership and int(ownership["cnt"] or 0) == 1:
                    session.run(
                        "MATCH (s:Skill {id: $skill_id}) DETACH DELETE s",
                        skill_id=skill_id,
                    )
            session.run(
                """
                MATCH (u:User {id: $uid})
                OPTIONAL MATCH (u)-[r]-(n)
                WITH u, collect(DISTINCT n) AS nodes
                DETACH DELETE u
                WITH nodes
                UNWIND nodes AS node
                WITH node WHERE node:User OR node:Trait OR node:Preference OR node.user_id IS NULL
                DETACH DELETE node
                """,
                uid=uid,
            ).consume()
    except Exception:
        logger.warning("账号销毁：Neo4j 图节点清理失败 account=%s", account_id, exc_info=True)


def _purge_account_owned_resources(account_id) -> None:
    """清空账号名下全部资产（复用各资源类型的物理删除与销毁逻辑，不产生回收站记录）。

    覆盖：知识库（含文档/分段/向量/上传文件记录 + 底层存储对象）、孤立上传文件、
    应用、工作流、会话（含消息/思考/变量）、记忆、定时任务、外部数据源、自建 API 工具 / MCP。
    """
    # 1. 知识库（快照携带文档/分段/上传文件仅用于取底层存储 key，随即物理删除并销毁）
    for (kb_id,) in db.session.query(KnowledgeBase.id).filter(
        KnowledgeBase.owner_account_id == account_id,
    ).all():
        snapshot = snapshot_knowledge_base(kb_id)
        physical_delete_knowledge_base(kb_id)
        if snapshot is not None:
            try:
                purge_knowledge_base(snapshot)
            except Exception:
                logger.warning("账号销毁：清理知识库存储对象失败 kb=%s", kb_id, exc_info=True)
    # 2. 孤立上传文件（未被知识库文档引用的）
    for (file_id,) in db.session.query(UploadFile.id).filter(
        UploadFile.account_id == account_id,
    ).all():
        snapshot = snapshot_upload_file(file_id)
        physical_delete_upload_file(file_id)
        if snapshot is not None:
            try:
                purge_upload_file(snapshot)
            except Exception:
                logger.warning("账号销毁：清理上传文件失败 file=%s", file_id, exc_info=True)
    # 3. 应用 / 工作流
    for (app_id,) in db.session.query(App.id).filter(App.account_id == account_id).all():
        physical_delete_generic("app", app_id)
    for (workflow_id,) in db.session.query(Workflow.id).filter(
        Workflow.account_id == account_id,
    ).all():
        physical_delete_generic("workflow", workflow_id)
    # 4. 会话（含消息/思考/变量）
    for (conversation_id,) in db.session.query(Conversation.id).filter(
        Conversation.created_by == account_id,
    ).all():
        snapshot = snapshot_conversation(conversation_id)
        if snapshot is not None:
            purge_conversation(snapshot)
    # 5. 记忆（PG user_memory + Neo4j 节点）
    for (memory_id,) in db.session.query(UserMemory.id).filter(
        UserMemory.owner_account_id == account_id,
    ).all():
        snapshot = snapshot_memory(memory_id)
        physical_delete_memory(memory_id)
        if snapshot is not None:
            purge_memory(snapshot)
    # 6. 定时任务（含运行记录）
    for (task_id,) in db.session.query(ScheduleTask.id).filter(
        ScheduleTask.account_id == account_id,
    ).all():
        snapshot = snapshot_schedule_task(task_id)
        physical_delete_schedule_task(task_id)
        if snapshot is not None:
            purge_schedule_task(snapshot)
    # 7. 外部数据源
    for (data_source_id,) in db.session.query(ExternalDataSource.id).filter(
        ExternalDataSource.owner_account_id == account_id,
    ).all():
        snapshot = snapshot_external_data_source(data_source_id)
        physical_delete_external_data_source(data_source_id)
        if snapshot is not None:
            purge_external_data_source(snapshot)
    # 8. 自建 API 工具 / MCP
    for (provider_id,) in db.session.query(ApiToolProvider.id).filter(
        ApiToolProvider.account_id == account_id,
    ).all():
        physical_delete_generic("api_tool", provider_id)
    for (provider_id,) in db.session.query(McpProvider.id).filter(
        McpProvider.account_id == account_id,
    ).all():
        physical_delete_generic("mcp", provider_id)


def purge_account(snapshot: dict[str, Any]) -> None:
    """到期销毁账号：全量清空账号所有资产与附属数据，不留任何孤儿。"""
    main_data = snapshot.get("main") or {}
    account_id = main_data.get("id")
    if not account_id:
        return

    # 1. 资产清空（知识库/文档/文件/应用/工作流/会话/记忆/任务/数据源/工具）
    try:
        _purge_account_owned_resources(account_id)
    except Exception:
        logger.warning("账号销毁：资产清空部分失败 account=%s", account_id, exc_info=True)

    # 2. 附属数据清空（会话/授权/密钥/设备/文件中心/标签/用量/路由日志/分销/计费）
    account_columns = (
        (AccountOAuth, AccountOAuth.account_id),
        (AccountSession, AccountSession.account_id),
        (AccountStorageUsage, AccountStorageUsage.account_id),
        (ApiKey, ApiKey.account_id),
        (DesktopDevice, DesktopDevice.account_id),
        (FileCenterEntry, FileCenterEntry.account_id),
        (KnowledgeBaseTag, KnowledgeBaseTag.account_id),
        (KnowledgeDocumentTag, KnowledgeDocumentTag.account_id),
        (RoutingLog, RoutingLog.account_id),
        (ReferralCode, ReferralCode.account_id),
        (BalanceAccount, BalanceAccount.account_id),
        (BalanceTransaction, BalanceTransaction.account_id),
        (WithdrawalRequest, WithdrawalRequest.account_id),
        (PurchaseOrder, PurchaseOrder.account_id),
        (ReturnRequest, ReturnRequest.account_id),
        (AutoRenewal, AutoRenewal.account_id),
        (Membership, Membership.account_id),
        (CreditAccount, CreditAccount.account_id),
        (CreditTransaction, CreditTransaction.account_id),
        (ToolConfirmation, ToolConfirmation.owner_account_id),
        (VideoVisualEmbedding, VideoVisualEmbedding.account_id),
        # 标签关联先于标签本身删除（避免外键顺序问题）
        (AppTag, AppTag.account_id),
        (WorkflowTag, WorkflowTag.account_id),
        (Tag, Tag.account_id),
    )
    for model, column in account_columns:
        try:
            db.session.query(model).filter(column == account_id).delete(synchronize_session=False)
        except Exception:
            logger.warning(
                "账号销毁：清理 %s 失败 account=%s", model.__tablename__, account_id, exc_info=True,
            )
    # 分销上下级关系（invitee 或 inviter 任一为该账号）
    try:
        db.session.query(DistributionRelation).filter(
            (DistributionRelation.invitee_account_id == account_id)
            | (DistributionRelation.inviter_account_id == account_id)
        ).delete(synchronize_session=False)
    except Exception:
        logger.warning("账号销毁：清理分销关系失败 account=%s", account_id, exc_info=True)
    # 计费对账记录（未在 internal.model 顶层导出，按需导入）
    try:
        from internal.model.billing import BillingReconciliation

        db.session.query(BillingReconciliation).filter(
            BillingReconciliation.account_id == account_id,
        ).delete(synchronize_session=False)
    except Exception:
        logger.warning("账号销毁：清理计费对账记录失败 account=%s", account_id, exc_info=True)

    # 3. Neo4j 记忆图节点
    _purge_account_neo4j(account_id)

    # 4. Redis 主体缓存键
    try:
        from internal.service.memory.memory_governor import MemoryGovernor

        MemoryGovernor()._clear_all_user_cache(str(account_id))
    except Exception:
        logger.warning("账号销毁：清理 Redis 缓存失败 account=%s", account_id, exc_info=True)

    # 5. 断开 FK 引用（保留管理员/审计记录，仅置空账号引用）后物理删除账号行
    try:
        db.session.query(AdminUser).filter(AdminUser.account_id == account_id).update(
            {AdminUser.account_id: None}, synchronize_session=False,
        )
        db.session.query(AuditLog).filter(AuditLog.account_id == account_id).update(
            {AuditLog.account_id: None}, synchronize_session=False,
        )
    except Exception:
        logger.warning("账号销毁：解绑管理员/审计引用失败 account=%s", account_id, exc_info=True)
    db.session.query(Account).filter(Account.id == account_id).delete(synchronize_session=False)
    logger.info("账号已彻底销毁 account=%s", account_id)


# ---------------------------------------------------------------------------
# 统一分发入口
# ---------------------------------------------------------------------------
def snapshot_resource(resource_type: str, resource_id, resource_key: str = "") -> dict[str, Any] | None:
    if resource_type == "knowledge_base":
        return snapshot_knowledge_base(resource_id)
    if resource_type == "system_prompt":
        return snapshot_system_prompt(resource_key)
    if resource_type == "knowledge_document":
        return snapshot_knowledge_document(resource_id)
    if resource_type == "upload_file":
        return snapshot_upload_file(resource_id)
    if resource_type == "os_file":
        # 本机文件记录不依赖 DB 快照（快照由 record_os_file_deletion 直接构造）
        return {}
    if resource_type == "schedule_task":
        return snapshot_schedule_task(resource_id)
    if resource_type == "external_data_source":
        return snapshot_external_data_source(resource_id)
    if resource_type == "conversation":
        return snapshot_conversation(resource_id)
    if resource_type == "memory":
        return snapshot_memory(resource_id)
    if resource_type == "account":
        return snapshot_account(resource_id)
    return snapshot_generic(resource_type, resource_id)


def physical_delete_resource(resource_type: str, resource_id, resource_key: str = "") -> None:
    if resource_type == "knowledge_base":
        physical_delete_knowledge_base(resource_id)
    elif resource_type == "system_prompt":
        physical_delete_system_prompt(resource_key)
    elif resource_type == "knowledge_document":
        physical_delete_knowledge_document(resource_id)
    elif resource_type == "upload_file":
        physical_delete_upload_file(resource_id)
    elif resource_type == "os_file":
        # 本机文件已由 worker 移入宿主机回收站，无平台 DB 记录可删
        pass
    elif resource_type == "schedule_task":
        physical_delete_schedule_task(resource_id)
    elif resource_type == "external_data_source":
        physical_delete_external_data_source(resource_id)
    elif resource_type == "conversation":
        # 软删除模式：数据保留（service 已标记 is_deleted），恢复时翻转
        physical_delete_conversation(resource_id)
    elif resource_type == "memory":
        # 软删除模式：user_memory 行与 Neo4j 节点数据保留（service 已标记 is_active=false）
        physical_delete_memory(resource_id)
    elif resource_type == "account":
        # 锁定模式：不删行、不清数据，仅置 status='recycled' + 吊销会话
        physical_delete_account(resource_id)
    else:
        physical_delete_generic(resource_type, resource_id)


def restore_resource(
    resource_type: str,
    snapshot: dict[str, Any],
    *,
    target_path: str = "",
    check_device: bool = False,
    confirm_device_mismatch: bool = False,
    account_id: Any = None,
) -> bool:
    if resource_type == "knowledge_base":
        return restore_knowledge_base(snapshot)
    if resource_type == "system_prompt":
        return restore_system_prompt(snapshot)
    if resource_type == "knowledge_document":
        return restore_knowledge_document(snapshot)
    if resource_type == "upload_file":
        return restore_upload_file(snapshot)
    if resource_type == "os_file":
        return restore_os_file(
            snapshot,
            target_path=target_path,
            check_device=check_device,
            confirm_device_mismatch=confirm_device_mismatch,
            account_id=account_id,
        )
    if resource_type == "schedule_task":
        return restore_schedule_task(snapshot)
    if resource_type == "external_data_source":
        return restore_external_data_source(snapshot)
    if resource_type == "conversation":
        return restore_conversation(snapshot)
    if resource_type == "memory":
        return restore_memory(snapshot)
    if resource_type == "account":
        return restore_account(snapshot)
    return restore_generic(resource_type, snapshot)


def purge_resource(
    resource_type: str, snapshot: dict[str, Any], *, account_id: Any = None
) -> None:
    """到期销毁收尾：knowledge_base/system_prompt 的资源记录在删除时已物理删除，
    其余类型的存储文件残留由对应业务清理；此处预留扩展点。"""
    if resource_type == "knowledge_document":
        purge_knowledge_document(snapshot)
    elif resource_type == "knowledge_base":
        purge_knowledge_base(snapshot)
    elif resource_type == "upload_file":
        purge_upload_file(snapshot)
    elif resource_type == "os_file":
        purge_os_file(snapshot, account_id=account_id)
    elif resource_type == "schedule_task":
        purge_schedule_task(snapshot)
    elif resource_type == "external_data_source":
        purge_external_data_source(snapshot)
    elif resource_type == "conversation":
        purge_conversation(snapshot)
    elif resource_type == "memory":
        purge_memory(snapshot)
    elif resource_type == "account":
        purge_account(snapshot)
    elif resource_type in ("app", "workflow", "skill", "mcp", "api_tool"):
        # 删除时已通过 physical_delete 清掉 DB 记录，预留文件清理扩展位
        pass
