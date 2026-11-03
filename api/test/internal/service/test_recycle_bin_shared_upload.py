"""回收站物理删除知识库/文档时，保留仍被文件中心引用的物理文件。"""

from types import SimpleNamespace
from uuid import uuid4

import internal.service.recycle_bin_handlers as handlers


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def all(self):
        return self.rows


def _patch(monkeypatch, file_rows, doc_rows):
    queue = [_Query(file_rows), _Query(doc_rows)]
    monkeypatch.setattr(
        handlers,
        "db",
        SimpleNamespace(session=SimpleNamespace(query=lambda *_a, **_kw: queue.pop(0))),
        raising=False,
    )


def test_upload_referenced_by_file_center_is_protected(monkeypatch):
    upload_id = uuid4()
    _patch(monkeypatch, [(upload_id,)], [])

    assert handlers._referenced_upload_file_ids([upload_id]) == {upload_id}


def test_upload_referenced_by_other_document_is_protected(monkeypatch):
    upload_id = uuid4()
    _patch(monkeypatch, [], [(upload_id,)])

    assert handlers._referenced_upload_file_ids([upload_id]) == {upload_id}


def test_unreferenced_upload_is_deletable(monkeypatch):
    upload_id = uuid4()
    _patch(monkeypatch, [], [])

    assert handlers._referenced_upload_file_ids([upload_id]) == set()
