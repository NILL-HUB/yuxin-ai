"""export_document 工具测试（替身服务，不触真实库/存储/文档渲染）。

覆盖 2026-10-19 新增的 ``workbench`` 声明——产物生成后前端自动打开右侧
「文件」作业面预览（与 video_draft 同一协议），以及既有 artifacts 信封契约。
"""
import json
import uuid

import app.http.module as module
from internal.core.tools.builtin_tools.providers.document_tools import export_document
from internal.service.document_export_service import DocumentExportResult


class _FakeExportService:
    def __init__(self, *, url: str = "https://example.com/files/report.docx"):
        self.calls = []
        self._url = url

    def export(self, account_id, *, title="", content="", fmt="docx", filename=""):
        self.calls.append(
            {"account_id": str(account_id), "title": title, "fmt": fmt, "filename": filename}
        )
        return DocumentExportResult(
            ok=True,
            file_id=str(uuid.uuid4()),
            name="季度报告.docx",
            size=1234,
            url=self._url,
            folder="产物",
        )


def _patch_service(monkeypatch, service):
    monkeypatch.setattr(module.injector, "get", lambda cls: service)
    return service


def test_export_declares_file_workbench(monkeypatch):
    service = _FakeExportService()
    _patch_service(monkeypatch, service)

    tool = export_document(account_id=str(uuid.uuid4()))
    payload = json.loads(tool._run(title="季度报告", content="# 标题\n正文", format="docx"))

    assert payload["ok"] is True
    assert payload["workbench"] == {
        "type": "file",
        "url": "https://example.com/files/report.docx",
        "name": "季度报告.docx",
        "extension": "docx",
    }
    assert payload["artifacts"][0]["extension"] == "docx"


def test_export_without_url_skips_workbench(monkeypatch):
    _patch_service(monkeypatch, _FakeExportService(url=""))

    tool = export_document(account_id=str(uuid.uuid4()))
    payload = json.loads(tool._run(title="空链接", content="正文", format="docx"))

    assert payload["ok"] is True
    assert "workbench" not in payload


def test_export_requires_account():
    tool = export_document()
    payload = json.loads(tool._run(title="x", content="y"))

    assert payload["ok"] is False
    assert "账号" in payload["error"]
