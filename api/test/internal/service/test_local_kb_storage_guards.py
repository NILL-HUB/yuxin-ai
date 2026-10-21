"""本地知识库纠偏用例：Web 直传拦截、本机销毁不释放配额、local_root 透传。"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

import internal.service.local_kb_storage_service as local_kb_service
import internal.service.recycle_bin_handlers as recycle_handlers
from internal.exception import ValidateErrorException
from internal.service.knowledge_base_service import KnowledgeBaseService
from internal.service.knowledge_media_extractor_service import (
    KnowledgeMediaExtractorService,
)


def test_local_kb_direct_upload_is_rejected_before_storage():
    service = object.__new__(KnowledgeBaseService)
    knowledge_base = SimpleNamespace(id=uuid4(), storage_location="local")
    service.get_accessible_base = lambda *_args, **_kwargs: knowledge_base
    service._assert_not_render_output_base = lambda *_args, **_kwargs: None

    with pytest.raises(ValidateErrorException) as excinfo:
        service.upload_document(
            knowledge_base.id,
            SimpleNamespace(filename="a.txt"),
            SimpleNamespace(id=uuid4()),
        )

    assert "本机知识库" in str(excinfo.value)


def test_purge_upload_file_desktop_local_trashes_without_releasing_quota(monkeypatch):
    calls = {}

    def _fake_delete(**kwargs):
        calls["delete"] = kwargs
        return {"ok": True}

    monkeypatch.setattr(local_kb_service, "delete_local_kb_file", _fake_delete)
    monkeypatch.setattr(
        recycle_handlers,
        "_delete_entries_by_upload_file",
        lambda upload_file_id: calls.update(entries=upload_file_id),
    )
    monkeypatch.setattr(
        recycle_handlers,
        "_release_storage_quota",
        lambda data: calls.update(release=data),
    )

    recycle_handlers.purge_upload_file(
        {
            "main": {
                "id": str(uuid4()),
                "account_id": str(uuid4()),
                "key": "C:/Users/me/Documents/钰见我本地素材/demo.mp4",
                "storage_backend": "desktop_local",
                "device_id": "dev-1",
            }
        }
    )

    assert calls["delete"]["path"].endswith("demo.mp4")
    assert calls["delete"]["device_id"] == "dev-1"
    assert "release" not in calls
    assert calls["entries"]


def test_local_root_prefers_document_metadata_then_knowledge_base():
    with_metadata = SimpleNamespace(
        metadata_={"local_root": "D:/custom-kb"}, knowledge_base=None
    )
    assert (
        KnowledgeMediaExtractorService._local_root_for(with_metadata)
        == "D:/custom-kb"
    )

    with_base = SimpleNamespace(
        metadata_={}, knowledge_base=SimpleNamespace(local_root="E:/kb-root")
    )
    assert (
        KnowledgeMediaExtractorService._local_root_for(with_base)
        == "E:/kb-root"
    )


def test_import_local_documents_registers_desktop_local_without_quota(monkeypatch):
    service = object.__new__(KnowledgeBaseService)
    knowledge_base = SimpleNamespace(
        id=uuid4(),
        storage_location="local",
        local_device_id="dev-1",
        local_root="D:/kb-root",
    )
    account = SimpleNamespace(id=uuid4())
    created = []

    def _fake_create(model, **kwargs):
        created.append((model.__name__, kwargs))
        return SimpleNamespace(id=uuid4(), name=kwargs.get("name") or "file")

    indexing = SimpleNamespace(build_document=lambda *args, **kwargs: created.append(("index", args)))
    service.get_accessible_base = lambda *_a, **_k: knowledge_base
    service._assert_not_render_output_base = lambda *_a, **_k: None
    service._assert_media_type_allowed = lambda *_a, **_k: None
    service.update = lambda *_a, **_k: None
    service.create = _fake_create
    service._get_knowledge_indexing_service = lambda: indexing
    monkeypatch.setattr(
        local_kb_service,
        "stat_local_kb_file",
        lambda **kwargs: {"ok": True, "exists": True, "size": 123, "is_dir": False},
    )

    documents = service.import_local_documents(
        knowledge_base.id,
        account,
        paths=["D:/kb-root/知识库/kb-1/demo.txt"],
        device_id="dev-1",
    )

    assert len(documents) == 1
    upload_kwargs = next(kwargs for name, kwargs in created if name == "UploadFile")
    assert upload_kwargs["storage_backend"] == "desktop_local"
    assert upload_kwargs["device_id"] == "dev-1"
    assert upload_kwargs["size"] == 123
    document_kwargs = next(kwargs for name, kwargs in created if name == "KnowledgeDocument")
    assert document_kwargs["metadata_"]["local_root"] == "D:/kb-root"
    assert any(name == "index" for name, _ in created)
