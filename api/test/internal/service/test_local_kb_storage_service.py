"""本地知识库设备通道单测（取根目录 / 按需读字节 / 删除）。

本地库（storage_location=local）的文件只存在于用户电脑上：
- 产物登记前要拿到**稳定目录**（worker 临时目录会被清扫）；
- 解析需要字节时按需拉取（原文件不上云）；
- 删除移入本机回收站。
桌面离线时一律给**可读错误**（不静默失败）。
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.service import local_kb_storage_service as mod


def test_root_requires_online_device(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: None)
    result = mod.resolve_local_kb_root(account_id=uuid4())
    assert result["ok"] is False
    assert result["unavailable"] is True
    assert "桌面" in result["error"]


def test_root_returns_device_dir(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(
        mod, "_post_local_file",
        lambda **_: {"ok": True, "root": r"C:\Users\me\Documents\钰见我本地素材", "device_id": "dev-1"},
    )
    result = mod.resolve_local_kb_root(account_id=uuid4())
    assert result["ok"] is True
    assert result["root"].endswith("钰见我本地素材")
    assert result["device_id"] == "dev-1"


def test_read_decodes_bytes_and_reports_size(monkeypatch):
    import base64

    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(
        mod, "_post_local_file",
        lambda **_: {"ok": True, "size_bytes": 5, "content_base64": base64.b64encode(b"hello").decode()},
    )
    result = mod.read_local_kb_file(account_id=uuid4(), path=r"D:\x\a.mp4")
    assert result["ok"] is True
    assert result["content"] == b"hello"
    assert result["size_bytes"] == 5


def test_read_requires_path():
    assert mod.read_local_kb_file(account_id=uuid4(), path="")["ok"] is False


def test_read_surfaces_device_error(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(mod, "_post_local_file", lambda **_: {"ok": False, "error": "path_outside_local_kb_root"})
    result = mod.read_local_kb_file(account_id=uuid4(), path=r"D:\other\a.mp4")
    assert result["ok"] is False
    assert "path_outside_local_kb_root" in result["error"]


def test_delete_moves_to_local_recycle_bin(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(mod, "_post_local_file", lambda **_: {"ok": True, "removed": True})
    result = mod.delete_local_kb_file(account_id=uuid4(), path=r"D:\x\a.mp4")
    assert result["ok"] is True and result["removed"] is True


def test_stat_reports_exists_size_and_type(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(
        mod,
        "_post_local_file",
        lambda **_: {"ok": True, "exists": True, "size": 9, "mtime": 123, "is_dir": False},
    )
    result = mod.stat_local_kb_file(
        account_id=uuid4(), path=r"D:\kb.txt", device_id="dev-1", root=r"D:\kb"
    )
    assert result == {"ok": True, "exists": True, "size": 9, "mtime": 123, "is_dir": False}
