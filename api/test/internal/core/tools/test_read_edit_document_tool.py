"""read_document / edit_document 工具测试（替身服务，不触 DB / 存储）。"""
import json
import uuid

import app.http.module as module
from internal.core.tools.builtin_tools.providers.document_tools import (
    edit_document,
    read_document,
)


class _FakeFileCenter:
    def __init__(self):
        self.saved = []
        self.content = b"# original"

    def read_file_bytes(self, account_id, entry_id):
        return {
            "name": "note.md",
            "extension": "md",
            "upload_file_id": "u1",
            "content": self.content,
        }

    def save_file_bytes(self, account_id, entry_id, *, content, base_version=""):
        self.saved.append({"content": content, "base_version": base_version})
        return {
            "ok": True,
            "entry_id": str(entry_id),
            "upload_file_id": "u2",
            "name": "note.md",
            "extension": "md",
            "url": "https://example.com/note.md",
        }


class _FakeDocumentEdit:
    def __init__(self):
        self.reads = []
        self.edits = []

    def read_structure(self, filename, content):
        self.reads.append((filename, content))
        return {"kind": "text", "content": content.decode("utf-8")}

    def apply_edits(self, filename, content, ops):
        self.edits.append((filename, ops))
        return b"# edited"


def _patch_services(monkeypatch, file_center, document_edit):
    def _get(cls):
        return file_center if cls.__name__ == "FileCenterService" else document_edit

    monkeypatch.setattr(module.injector, "get", _get)


def test_read_document_returns_structure_and_base_version(monkeypatch):
    file_center, document_edit = _FakeFileCenter(), _FakeDocumentEdit()
    _patch_services(monkeypatch, file_center, document_edit)

    tool = read_document(account_id=str(uuid.uuid4()))
    payload = json.loads(tool._run(entry_id=str(uuid.uuid4())))

    assert payload["ok"] is True
    assert payload["base_version"] == "u1"
    assert payload["name"] == "note.md"
    assert payload["structure"]["content"] == "# original"


def test_edit_document_saves_new_version_and_declares_workbench(monkeypatch):
    file_center, document_edit = _FakeFileCenter(), _FakeDocumentEdit()
    _patch_services(monkeypatch, file_center, document_edit)
    entry_id = str(uuid.uuid4())

    tool = edit_document(account_id=str(uuid.uuid4()))
    payload = json.loads(
        tool._run(
            entry_id=entry_id,
            base_version="u1",
            ops=[{"op": "set_content", "content": "# edited"}],
            summary="改标题",
        )
    )

    assert payload["ok"] is True
    assert payload["upload_file_id"] == "u2"
    assert payload["workbench"] == {
        "type": "file",
        "url": "https://example.com/note.md",
        "name": "note.md",
        "extension": "md",
        "entry_id": entry_id,
        "upload_file_id": "u2",
    }
    assert file_center.saved[-1]["base_version"] == "u1"
    assert document_edit.edits[-1][1] == [{"op": "set_content", "content": "# edited"}]


def test_edit_document_rejects_empty_ops(monkeypatch):
    _patch_services(monkeypatch, _FakeFileCenter(), _FakeDocumentEdit())

    tool = edit_document(account_id=str(uuid.uuid4()))
    payload = json.loads(
        tool._run(entry_id=str(uuid.uuid4()), base_version="u1", ops=[])
    )

    assert payload["ok"] is False
    assert "ops" in payload["error"]


def test_read_document_rejects_invalid_entry_id(monkeypatch):
    _patch_services(monkeypatch, _FakeFileCenter(), _FakeDocumentEdit())

    tool = read_document(account_id=str(uuid.uuid4()))
    payload = json.loads(tool._run(entry_id="not-a-uuid"))

    assert payload["ok"] is False
    assert "entry_id" in payload["error"]
