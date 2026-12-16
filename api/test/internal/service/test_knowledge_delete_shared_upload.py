"""删除知识库文档不能误删仍被文件中心/其他文档引用的物理文件。"""

from types import SimpleNamespace
from uuid import uuid4

from internal.service.knowledge_base_service import KnowledgeBaseService


def _service():
    service = KnowledgeBaseService.__new__(KnowledgeBaseService)
    service.db = SimpleNamespace(session=SimpleNamespace())
    return service


def _patch_references(monkeypatch, referenced: bool):
    captured = {}

    def _fake(ids, **kwargs):
        captured.update({"ids": list(ids), **kwargs})
        if referenced:
            return {str(ids[0]): {"referenced": True}}
        return {str(ids[0]): {"referenced": False}}

    monkeypatch.setattr(
        "internal.service.upload_file_service.collect_upload_file_references", _fake
    )
    return captured


def test_file_center_reference_blocks_upload_delete(monkeypatch):
    _patch_references(monkeypatch, True)
    assert _service()._upload_file_referenced_elsewhere(uuid4()) is True


def test_other_knowledge_document_reference_blocks_upload_delete(monkeypatch):
    _patch_references(monkeypatch, True)
    assert _service()._upload_file_referenced_elsewhere(uuid4()) is True


def test_unreferenced_upload_can_be_deleted_with_document(monkeypatch):
    _patch_references(monkeypatch, False)
    assert _service()._upload_file_referenced_elsewhere(uuid4()) is False


def test_excludes_document_id_forwarded(monkeypatch):
    captured = _patch_references(monkeypatch, False)
    doc_id = uuid4()
    _service()._upload_file_referenced_elsewhere(uuid4(), exclude_document_id=doc_id)
    assert captured["exclude_knowledge_document_ids"] == [doc_id]
