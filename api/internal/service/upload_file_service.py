"""UploadFile service and unified physical-file reference lookup."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from injector import inject
from sqlalchemy import or_

from internal.extension.database_extension import db as default_db
from internal.model import FileCenterEntry, KnowledgeDocument, UploadFile
from pkg.sqlalchemy import SQLAlchemy

from .base_service import BaseService


def _uid(value: Any) -> str:
    return str(value)


def collect_upload_file_references(
    upload_file_ids: Iterable[Any],
    *,
    session: Any = None,
    exclude_file_center_entry_ids: Iterable[Any] | None = None,
    exclude_knowledge_document_ids: Iterable[Any] | None = None,
    exclude_knowledge_base_ids: Iterable[Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return references held by file-center entries, original snapshots and knowledge docs."""
    session = session or default_db.session
    ids: list[Any] = []
    seen: set[str] = set()
    for item in upload_file_ids or []:
        if item is None:
            continue
        key = _uid(item)
        if key in seen:
            continue
        seen.add(key)
        ids.append(item)
    result: dict[str, dict[str, Any]] = {}
    for item in ids:
        result[_uid(item)] = {
            "upload_file_id": item,
            "file_center_entries": [],
            "knowledge_documents": [],
            "referenced": False,
        }
    if not ids:
        return result

    entry_excludes = [x for x in (exclude_file_center_entry_ids or []) if x is not None]
    doc_excludes = [x for x in (exclude_knowledge_document_ids or []) if x is not None]
    base_excludes = [x for x in (exclude_knowledge_base_ids or []) if x is not None]

    entry_query = session.query(
        FileCenterEntry.id,
        FileCenterEntry.upload_file_id,
        FileCenterEntry.original_upload_file_id,
    ).filter(
        or_(
            FileCenterEntry.upload_file_id.in_(ids),
            FileCenterEntry.original_upload_file_id.in_(ids),
        )
    )
    if entry_excludes:
        entry_query = entry_query.filter(~FileCenterEntry.id.in_(entry_excludes))

    for entry_id, current_id, original_id in entry_query.all():
        if current_id is not None and _uid(current_id) in result:
            result[_uid(current_id)]["file_center_entries"].append(
                {"entry_id": _uid(entry_id), "role": "current"}
            )
        if original_id is not None and _uid(original_id) in result:
            result[_uid(original_id)]["file_center_entries"].append(
                {"entry_id": _uid(entry_id), "role": "original"}
            )

    doc_query = session.query(
        KnowledgeDocument.id,
        KnowledgeDocument.upload_file_id,
        KnowledgeDocument.knowledge_base_id,
        KnowledgeDocument.name,
    ).filter(KnowledgeDocument.upload_file_id.in_(ids))
    if doc_excludes:
        doc_query = doc_query.filter(~KnowledgeDocument.id.in_(doc_excludes))
    if base_excludes:
        doc_query = doc_query.filter(~KnowledgeDocument.knowledge_base_id.in_(base_excludes))
    for doc_id, file_id, base_id, doc_name in doc_query.all():
        if file_id is None or _uid(file_id) not in result:
            continue
        result[_uid(file_id)]["knowledge_documents"].append(
            {"document_id": _uid(doc_id),
             "knowledge_base_id": _uid(base_id) if base_id else "",
             "document_name": str(doc_name or "")}
        )

    for info in result.values():
        info["referenced"] = bool(
            info["file_center_entries"] or info["knowledge_documents"]
        )
    return result


def referenced_upload_file_ids(
    upload_file_ids: Iterable[Any],
    *,
    session: Any = None,
    exclude_file_center_entry_ids: Iterable[Any] | None = None,
    exclude_knowledge_document_ids: Iterable[Any] | None = None,
    exclude_knowledge_base_ids: Iterable[Any] | None = None,
) -> set[str]:
    refs = collect_upload_file_references(
        upload_file_ids,
        session=session,
        exclude_file_center_entry_ids=exclude_file_center_entry_ids,
        exclude_knowledge_document_ids=exclude_knowledge_document_ids,
        exclude_knowledge_base_ids=exclude_knowledge_base_ids,
    )
    return {key for key, info in refs.items() if info["referenced"]}


@inject
@dataclass
class UploadFileService(BaseService):
    """Upload file record service."""

    db: SQLAlchemy

    def create_upload_file(self, **kwargs) -> UploadFile:
        return self.create(UploadFile, **kwargs)

    def collect_references(self, upload_file_ids, **excludes):
        return collect_upload_file_references(
            upload_file_ids,
            session=self.db.session,
            **excludes,
        )


def collect_asset_profiles(
    account_id,
    upload_file_ids: Iterable[Any],
    *,
    entry_ids: Iterable[Any] | None = None,
    session: Any = None,
) -> dict[str, Any]:
    """统一资产关联门面：一次返回物理文件的整理记录、知识引用与「我的资产」状态。"""
    from internal.model import KnowledgeBase

    session = session or default_db.session
    upload_ids: list[Any] = []
    seen: set[str] = set()
    for item in upload_file_ids or []:
        if item is None:
            continue
        key = _uid(item)
        if key in seen:
            continue
        seen.add(key)
        upload_ids.append(item)
    by_upload: dict[str, dict[str, Any]] = {
        _uid(item): {
            "upload_file_id": item,
            "file_center_entries": [],
            "knowledge_references": [],
            "in_my_assets": False,
        }
        for item in upload_ids
    }
    entries_by_id: dict[str, dict[str, Any]] = {}
    entry_conds = []
    if upload_ids:
        entry_conds.append(FileCenterEntry.upload_file_id.in_(upload_ids))
        entry_conds.append(FileCenterEntry.original_upload_file_id.in_(upload_ids))
    if entry_ids:
        entry_conds.append(FileCenterEntry.id.in_([x for x in entry_ids if x is not None]))
    if entry_conds:
        entries = (
            session.query(FileCenterEntry)
            .filter(FileCenterEntry.account_id == account_id, or_(*entry_conds))
            .all()
        )
        for entry in entries:
            payload = {
                "entry_id": _uid(entry.id),
                "name": str(getattr(entry, "name", "") or ""),
                "upload_file_id": (
                    _uid(entry.upload_file_id) if entry.upload_file_id is not None else ""
                ),
                "original_upload_file_id": (
                    _uid(entry.original_upload_file_id)
                    if entry.original_upload_file_id is not None
                    else ""
                ),
                "source": str(getattr(entry, "source", "") or ""),
                "origin": getattr(entry, "origin", None),
            }
            entries_by_id[_uid(entry.id)] = payload
            if entry.upload_file_id is not None and _uid(entry.upload_file_id) in by_upload:
                by_upload[_uid(entry.upload_file_id)]["file_center_entries"].append(
                    {**payload, "role": "current"}
                )
            if (
                entry.original_upload_file_id is not None
                and _uid(entry.original_upload_file_id) in by_upload
            ):
                by_upload[_uid(entry.original_upload_file_id)]["file_center_entries"].append(
                    {**payload, "role": "original"}
                )
    if upload_ids:
        rows = (
            session.query(
                KnowledgeDocument.id,
                KnowledgeDocument.upload_file_id,
                KnowledgeDocument.name,
                KnowledgeDocument.source_type,
                KnowledgeBase.id,
                KnowledgeBase.name,
                KnowledgeBase.created_from,
            )
            .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.knowledge_base_id)
            .filter(
                KnowledgeDocument.owner_account_id == account_id,
                KnowledgeDocument.upload_file_id.in_(upload_ids),
            )
            .order_by(KnowledgeDocument.created_at.asc())
            .all()
        )
        for doc_id, upload_id, doc_name, source_type, base_id, base_name, created_from in rows:
            key = _uid(upload_id)
            if key not in by_upload:
                continue
            by_upload[key]["knowledge_references"].append(
                {
                    "document_id": _uid(doc_id),
                    "document_name": str(doc_name or ""),
                    "knowledge_base_id": _uid(base_id),
                    "knowledge_base_name": str(base_name or ""),
                    "knowledge_base_created_from": str(created_from or ""),
                    "source_type": str(source_type or ""),
                }
            )
    for info in by_upload.values():
        info["in_my_assets"] = any(
            ref.get("knowledge_base_created_from") == "my_assets"
            for ref in info["knowledge_references"]
        )
    return {"by_upload": by_upload, "entries_by_id": entries_by_id}
