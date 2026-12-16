"""回收站物理删除知识库/文档时，保留仍被文件中心/知识文档引用的物理文件。"""

from uuid import uuid4

import internal.service.recycle_bin_handlers as handlers


def _patch(monkeypatch, referenced_ids):
    monkeypatch.setattr(
        "internal.service.upload_file_service.referenced_upload_file_ids",
        lambda *_a, **_kw: set(referenced_ids),
    )


def test_upload_referenced_by_file_center_is_protected(monkeypatch):
    upload_id = uuid4()
    _patch(monkeypatch, [str(upload_id)])

    assert handlers._referenced_upload_file_ids([upload_id]) == {upload_id}


def test_upload_referenced_by_other_document_is_protected(monkeypatch):
    upload_id = uuid4()
    _patch(monkeypatch, [str(upload_id)])

    assert handlers._referenced_upload_file_ids([upload_id]) == {upload_id}


def test_unreferenced_upload_is_deletable(monkeypatch):
    upload_id = uuid4()
    _patch(monkeypatch, [])

    assert handlers._referenced_upload_file_ids([upload_id]) == set()


def test_excludes_are_forwarded(monkeypatch):
    upload_id = uuid4()
    captured = {}

    def _fake(ids, **kwargs):
        captured.update(kwargs)
        return set()

    monkeypatch.setattr(
        "internal.service.upload_file_service.referenced_upload_file_ids", _fake
    )
    handlers._referenced_upload_file_ids(
        [upload_id], exclude_document_id="d1", exclude_base_id="b1"
    )
    assert captured["exclude_knowledge_document_ids"] == ["d1"]
    assert captured["exclude_knowledge_base_ids"] == ["b1"]
