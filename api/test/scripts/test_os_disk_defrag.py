"""磁盘碎片整理引擎单测：输出解析、建议、守卫与 dry-run（不真正调用 defrag）。"""

import json
import os
from pathlib import Path

import pytest

import scripts.os_disk_defrag as defrag


CHINESE_ANALYZE_OUTPUT = """
正在分析 C:...
卷信息:
        卷大小             = 476.9 GB
        可用空间           = 178.1 GB
        总碎片率           = 12%
        媒体类型           = 固态硬盘
"""

ENGLISH_ANALYZE_OUTPUT = """
Analyzing C:...
Volume information:
        Volume size        = 476.9 GB
        Free space         = 178.1 GB
        Total fragmentation = 3%
        Media type         = Hard disk drive
"""


@pytest.fixture(autouse=True)
def _manifest_dir(tmp_path, monkeypatch):
    manifest = tmp_path / "defrag-manifest"
    monkeypatch.setenv("OS_DEFRAG_MANIFEST_DIR", str(manifest))
    yield manifest


def test_parse_chinese_output():
    parsed = defrag._parse_defrag_output(CHINESE_ANALYZE_OUTPUT)
    assert parsed["fragmentation_percent"] == 12.0
    assert parsed["media_type"] == "ssd"
    assert parsed["volume_size"] == "476.9 GB"


def test_parse_english_output():
    parsed = defrag._parse_defrag_output(ENGLISH_ANALYZE_OUTPUT)
    assert parsed["fragmentation_percent"] == 3.0
    assert parsed["media_type"] == "hdd"


def test_recommendation_reacts_to_media_and_fragmentation():
    assert "固态盘" in defrag._recommend("ssd", 30)
    assert "建议执行碎片整理" in defrag._recommend("hdd", 15)
    assert "正常" in defrag._recommend("hdd", 2)
    assert "只读分析" in defrag._recommend("", None)


def test_validate_drive_rejects_bad_format(monkeypatch):
    assert defrag._validate_drive("notadrive")["ok"] is False
    monkeypatch.setattr(defrag, "_is_windows", lambda: True)
    monkeypatch.setattr(defrag, "_drive_type", lambda root: 3)
    assert defrag._validate_drive("C:\\")["ok"] is True


def test_optimize_requires_confirm(monkeypatch):
    monkeypatch.setattr(defrag, "_validate_drive", lambda drive: {"ok": True, "drive": "C:"})
    result = defrag.optimize("C:", confirm=False)
    assert result["ok"] is True
    assert result["dry_run"] is True
    assert result["plan"]["flag"] == "/O"


def test_optimize_rejects_unknown_mode(monkeypatch):
    monkeypatch.setattr(defrag, "_validate_drive", lambda drive: {"ok": True, "drive": "C:"})
    result = defrag.optimize("C:", mode="wipe", confirm=True)
    assert result["ok"] is False
    assert "mode" in result["error"]


def test_optimize_non_windows_reports_unsupported(monkeypatch):
    monkeypatch.setattr(defrag, "_validate_drive", lambda drive: {"ok": True, "drive": "C:"})
    monkeypatch.setattr(defrag, "_is_windows", lambda: False)
    result = defrag.optimize("C:", confirm=True)
    assert result["ok"] is False
    assert "Windows" in result["error"]


def test_optimize_records_run_in_manifest(monkeypatch):
    monkeypatch.setattr(defrag, "_validate_drive", lambda drive: {"ok": True, "drive": "C:"})
    monkeypatch.setattr(defrag, "_is_windows", lambda: True)
    monkeypatch.setattr(defrag, "is_admin", lambda: True)
    monkeypatch.setattr(
        defrag, "_run_defrag",
        lambda drive, flag, timeout_seconds: {
            "ok": True, "returncode": 0, "output": CHINESE_ANALYZE_OUTPUT,
            "parsed": defrag._parse_defrag_output(CHINESE_ANALYZE_OUTPUT),
        },
    )

    result = defrag.optimize("C:", mode="auto", confirm=True)

    assert result["ok"] is True
    assert result["entry"]["drive"] == "C:"
    assert result["fragmentation_percent"] == 12.0
    manifest = Path(os.environ["OS_DEFRAG_MANIFEST_DIR"]) / defrag.MANIFEST_NAME
    saved = json.loads(manifest.read_text(encoding="utf-8").splitlines()[0])
    assert saved["mode"] == "auto"
    listed = defrag.status("C:")
    assert listed["runs"][-1]["drive"] == "C:"


def test_analyze_reports_needs_admin_without_privilege(monkeypatch):
    monkeypatch.setattr(defrag, "_validate_drive", lambda drive: {"ok": True, "drive": "C:"})
    monkeypatch.setattr(defrag, "_is_windows", lambda: True)
    monkeypatch.setattr(defrag, "is_admin", lambda: False)
    result = defrag.analyze("C:")
    assert result["ok"] is True
    assert result["needs_admin"] is True
    assert "管理员" in result["message"]


def test_defrag_operation_dispatch(monkeypatch):
    assert defrag.defrag_operation({"op": "bogus"})["ok"] is False
    monkeypatch.setattr(defrag, "_validate_drive", lambda drive: {"ok": True, "drive": "C:"})
    assert defrag.defrag_operation({"op": "status"})["ok"] is True
