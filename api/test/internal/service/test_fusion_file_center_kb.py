"""文件中心×知识库融合核心集成测试（真实开发库，测试后定向清理）。"""
import random
import uuid
from types import SimpleNamespace

import pytest

from internal.entity.knowledge_entity import KnowledgeCreatedFrom
from internal.exception import ValidateErrorException
from internal.extension.database_extension import db
from internal.model import (
    Account,
    FileCenterEntry,
    KnowledgeBase,
    KnowledgeDocument,
    UploadFile,
)
from internal.service.file_center_service import FileCenterService
from internal.service.knowledge_base_service import KnowledgeBaseService


class _FakeRecycle:
    def __init__(self):
        self.calls = []

    def delete_resource(self, **kwargs):
        self.calls.append(kwargs)
        return True


@pytest.fixture
def env():
    from app.http.app import app

    with app.app_context():
        created = {"accounts": [], "bases": [], "docs": [], "files": [], "entries": []}
        yield created
        db.session.rollback()
        doc_ids = [d.id for d in created["docs"]]
        if doc_ids:
            db.session.query(KnowledgeDocument).filter(KnowledgeDocument.id.in_(doc_ids)).delete(synchronize_session=False)
        doc_ids_from_db = [
            r[0]
            for r in db.session.query(KnowledgeDocument.id)
            .filter(KnowledgeDocument.owner_account_id.in_([a.id for a in created["accounts"]]))
            .all()
        ] if created["accounts"] else []
        if doc_ids_from_db:
            db.session.query(KnowledgeDocument).filter(KnowledgeDocument.id.in_(doc_ids_from_db)).delete(synchronize_session=False)
        if created["bases"]:
            db.session.query(KnowledgeBase).filter(
                KnowledgeBase.id.in_([b.id for b in created["bases"]])
            ).delete(synchronize_session=False)
        if created["accounts"]:
            aid = [a.id for a in created["accounts"]]
            db.session.query(KnowledgeBase).filter(KnowledgeBase.owner_account_id.in_(aid)).delete(synchronize_session=False)
            db.session.query(FileCenterEntry).filter(FileCenterEntry.account_id.in_(aid)).delete(synchronize_session=False)
            db.session.query(UploadFile).filter(UploadFile.account_id.in_(aid)).delete(synchronize_session=False)
            db.session.query(Account).filter(Account.id.in_(aid)).delete(synchronize_session=False)
        db.session.commit()


def _account(env):
    acc = Account(
        name="融合测试账号",
        username=f"fusion_{uuid.uuid4().hex[:8]}",
        email=f"fusion_{uuid.uuid4().hex[:8]}@example.invalid",
        user_no=str(random.randint(10000000, 99999999)),
        status="active",
    )
    db.session.add(acc)
    db.session.commit()
    env["accounts"].append(acc)
    return acc


def _base(env, account, name="测试库", created_from="manual_upload", settings=None, enabled=True):
    base = KnowledgeBase(
        name=name,
        description="",
        knowledge_scope="user_content",
        base_type="mixed",
        partition_mode="none",
        owner_account_id=account.id,
        operation_context="user",
        visibility_scope="private",
        created_from=created_from,
        settings=settings or {},
        enabled=enabled,
    )
    db.session.add(base)
    db.session.commit()
    env["bases"].append(base)
    return base


def _upload(env, account, name="a.txt"):
    uf = UploadFile(
        account_id=account.id,
        name=name,
        key=f"tests/{uuid.uuid4().hex}-{name}",
        size=10,
        extension=name.rsplit(".", 1)[-1].lower() if "." in name else "txt",
        mime_type="text/plain",
        hash="h",
        storage_backend="local",
    )
    db.session.add(uf)
    db.session.commit()
    env["files"].append(uf)
    return uf


def _doc(env, account, base, uf, name=None, upload_file_id=None, metadata=None, status="completed"):
    doc = KnowledgeDocument(
        knowledge_base_id=base.id,
        owner_account_id=account.id,
        name=name or uf.name,
        content_type="document",
        source_type="manual_upload",
        source_id=str(upload_file_id or uf.id),
        upload_file_id=upload_file_id or uf.id,
        media_type="document",
        parse_profile={},
        metadata_=metadata or {},
        status=status,
    )
    db.session.add(doc)
    db.session.commit()
    env["docs"].append(doc)
    return doc


def test_list_all_files_unifies_knowledge_docs(env):
    acc = _account(env)
    base = _base(env, acc)
    svc = FileCenterService()
    uf1 = _upload(env, acc, "listed.txt")
    entry = svc.import_upload_file(acc.id, upload_file_id=uf1.id, parent_id=None, name="listed.txt")
    _doc(env, acc, base, uf1)
    uf2 = _upload(env, acc, "kb-only.txt")
    _doc(env, acc, base, uf2)

    result = svc.list_all_files(account_id=acc.id)
    assert result["total"] == 2
    by_name = {item["name"]: item for item in result["items"]}
    assert by_name["listed.txt"]["organized"] is True
    assert by_name["listed.txt"]["entry_id"] == str(entry.id)
    assert len(by_name["listed.txt"]["knowledge_references"]) == 1
    assert by_name["kb-only.txt"]["read_only"] is True
    assert by_name["kb-only.txt"]["entry_id"] is None
    assert by_name["kb-only.txt"]["source"] == "knowledge"

    knowledge_only = svc.list_all_files(account_id=acc.id, source="knowledge")
    assert knowledge_only["total"] == 2
    with pytest.raises(ValidateErrorException):
        svc.list_all_files(account_id=acc.id, source="bad")


def test_delete_preserves_original_snapshot_referenced_by_knowledge(env):
    acc = _account(env)
    base = _base(env, acc)
    svc = FileCenterService()
    fake = _FakeRecycle()
    svc.recycle_bin_service = fake
    original = _upload(env, acc, "orig.txt")
    current = _upload(env, acc, "current.txt")
    entry = FileCenterEntry(
        account_id=acc.id,
        parent_id=None,
        name="current.txt",
        is_folder=False,
        upload_file_id=current.id,
        original_upload_file_id=original.id,
        source="upload",
    )
    db.session.add(entry)
    db.session.commit()
    env["entries"].append(entry)
    _doc(env, acc, base, original)

    svc.delete_node(acc.id, entry.id)
    assert [c["resource_id"] for c in fake.calls] == [current.id]
    assert db.session.query(UploadFile.id).filter(UploadFile.id == original.id).first() is not None


def test_add_to_knowledge_base_idempotent_and_cross_library_confirm(env, monkeypatch):
    acc = _account(env)
    base1 = _base(env, acc, "库一")
    base2 = _base(env, acc, "库二")
    svc = FileCenterService()
    uf = _upload(env, acc, "join.txt")
    entry = svc.import_upload_file(acc.id, upload_file_id=uf.id, parent_id=None, name="join.txt")
    monkeypatch.setattr(
        KnowledgeBaseService, "_dispatch_document_indexing", lambda self, doc_id, account: True
    )

    options = svc.list_add_to_knowledge_options(acc, entry.id)
    assert {item["name"] for item in options["knowledge_bases"]} == {"库一", "库二"}

    first = svc.add_entry_to_knowledge_base(acc, entry.id, base1.id)
    assert first["created"] is True
    assert db.session.query(UploadFile).filter(UploadFile.id == uf.id).count() == 1
    doc = db.session.query(KnowledgeDocument).filter(KnowledgeDocument.id == uuid.UUID(first["document_id"])).one()
    assert doc.source_type == KnowledgeCreatedFrom.FILE_CENTER.value
    assert doc.metadata_.get("file_center_entry_id") == str(entry.id)

    again = svc.add_entry_to_knowledge_base(acc, entry.id, base1.id)
    assert again["created"] is False and again["already_exists"] is True
    assert db.session.query(KnowledgeDocument).filter(KnowledgeDocument.upload_file_id == uf.id).count() == 1

    with pytest.raises(ValidateErrorException):
        svc.add_entry_to_knowledge_base(acc, entry.id, base2.id)
    second = svc.add_entry_to_knowledge_base(
        acc, entry.id, base2.id, confirm_duplicate=True
    )
    assert second["created"] is True
    assert db.session.query(UploadFile).filter(UploadFile.id == uf.id).count() == 1


def test_my_assets_auto_collect_toggle_and_search_flag(env, monkeypatch):
    from app.http.module import injector

    acc = _account(env)
    monkeypatch.setattr(
        KnowledgeBaseService, "_dispatch_document_indexing", lambda self, doc_id, account: True
    )
    monkeypatch.setattr(
        KnowledgeBaseService,
        "auto_select_embedding_model",
        lambda self: SimpleNamespace(id=None),
    )
    svc = injector.get(KnowledgeBaseService)
    uf = _upload(env, acc, "asset.png")
    doc = svc.store_generated_artifact(acc, uf, name="生成图片")
    assert doc is not None
    base = svc.get_or_create_my_assets_base(acc)
    assert base.created_from == KnowledgeCreatedFrom.MY_ASSETS.value
    assert base.settings.get("auto_collect_artifacts") is True
    assert doc.source_type == KnowledgeCreatedFrom.AGENT_ARTIFACT.value

    req = SimpleNamespace(
        name=SimpleNamespace(data=base.name),
        icon=SimpleNamespace(data=""),
        description=SimpleNamespace(data=base.description or ""),
        storage_location=SimpleNamespace(data=""),
        enabled=SimpleNamespace(data=None),
        auto_collect_artifacts=SimpleNamespace(data=False),
    )
    svc.update_user_content_base(base.id, req, acc)
    base = db.session.query(KnowledgeBase).filter(KnowledgeBase.id == base.id).one()
    assert base.settings.get("auto_collect_artifacts") is False
    assert svc.get_or_create_my_assets_base(acc).settings.get("auto_collect_artifacts") is False
    uf2 = _upload(env, acc, "asset2.png")
    assert svc.store_generated_artifact(acc, uf2, name="生成图片2") is None

    req.enabled = SimpleNamespace(data=False)
    req.auto_collect_artifacts = SimpleNamespace(data=None)
    svc.update_user_content_base(base.id, req, acc)
    base = db.session.query(KnowledgeBase).filter(KnowledgeBase.id == base.id).one()
    assert base.enabled is False


def test_document_source_state_detects_outdated_and_reparse_switches_version(
    env, monkeypatch
):
    from app.http.module import injector

    acc = _account(env)
    base = _base(env, acc)
    orig = _upload(env, acc, "orig.txt")
    old_mid = _upload(env, acc, "mid.txt")
    latest = _upload(env, acc, "latest.txt")
    entry = FileCenterEntry(
        account_id=acc.id,
        parent_id=None,
        name="latest.txt",
        is_folder=False,
        upload_file_id=latest.id,
        original_upload_file_id=orig.id,
        source="upload",
    )
    db.session.add(entry)
    db.session.commit()
    env["entries"].append(entry)
    doc = _doc(
        env, acc, base, old_mid,
        upload_file_id=old_mid.id,
        metadata={"file_center_entry_id": str(entry.id)},
    )
    svc = injector.get(KnowledgeBaseService)
    svc._enrich_document_source_state([doc], acc)
    assert doc.source_outdated is True
    assert doc.source_entry_id == str(entry.id)
    assert doc.source_latest_upload_file_id == str(latest.id)

    dispatched = []
    import internal.task.knowledge_indexing_tasks as tasks_mod

    monkeypatch.setattr(
        tasks_mod,
        "build_document_task",
        SimpleNamespace(delay=lambda *a, **k: dispatched.append((a, k))),
    )
    result = svc.reparse_document(base.id, doc.id, acc)
    assert result["dispatched"] is True
    doc = db.session.query(KnowledgeDocument).filter(KnowledgeDocument.id == doc.id).one()
    assert doc.upload_file_id == latest.id
    assert doc.status == "waiting"
    assert str(doc.metadata_.get("upload_file_id")) == str(latest.id)
    assert db.session.query(UploadFile.id).filter(UploadFile.id == old_mid.id).first() is None
    assert db.session.query(UploadFile.id).filter(UploadFile.id == orig.id).first() is not None
