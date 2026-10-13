"""os worker /system 端点测试：进程列表（跨平台真跑）与 Windows 专属 op 的平台守卫。

平台守卫保证非 Windows 主机（Linux CI / 容器）不崩溃、返回结构化错误；
Windows 真机的实际功能验收（显示器/注册表/通知/剪贴板）见实施计划 P0 验收清单。
"""

import os
import sys
import types

import pytest

from scripts.os_automation_worker import (
    _system_clipboard_get,
    _system_clipboard_set,
    _system_display_info,
    _system_notify,
    _system_operation,
    _system_process_list,
    _system_registry_get,
    _system_registry_list,
)


# ---------------------------------------------------------------------------
# op 分派
# ---------------------------------------------------------------------------


def test_system_operation_rejects_unknown_op():
    result = _system_operation({"op": "nope"})
    assert result["ok"] is False
    assert "op 必须为" in result["error"]


def test_system_operation_dispatches_process_list():
    result = _system_operation({"op": "process_list", "limit": 3})
    assert result["ok"] is True
    assert "processes" in result


# ---------------------------------------------------------------------------
# process_list（跨平台）
# ---------------------------------------------------------------------------


def test_system_process_list_returns_sorted_rows():
    result = _system_process_list({"sort_by": "memory", "limit": 5})
    assert result["ok"] is True
    assert result["total"] >= 1
    assert len(result["processes"]) <= 5
    first = result["processes"][0]
    assert {"pid", "name", "cpu_percent", "memory_mb"} <= set(first)
    memory_values = [row["memory_mb"] for row in result["processes"]]
    assert memory_values == sorted(memory_values, reverse=True)


def test_system_process_list_name_sort_ascending():
    result = _system_process_list({"sort_by": "name", "limit": 10})
    assert result["ok"] is True
    names = [row["name"].lower() for row in result["processes"]]
    assert names == sorted(names)


def test_system_process_list_name_filter():
    result = _system_process_list({"name_filter": "python", "limit": 50})
    assert result["ok"] is True
    assert all("python" in row["name"].lower() for row in result["processes"])


def test_system_process_list_limit_clamped():
    result = _system_process_list({"limit": 999})
    assert result["ok"] is True
    assert len(result["processes"]) <= 50


# ---------------------------------------------------------------------------
# Windows 专属 op 的平台守卫（非 Windows 返回结构化错误，不抛异常）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="平台守卫仅在非 Windows 生效")
def test_windows_only_ops_return_guard_on_non_windows():
    cases = [
        (_system_display_info, {}),
        (_system_registry_get, {"path": "Software"}),
        (_system_registry_list, {"path": "Software"}),
        (_system_notify, {"message": "hello"}),
    ]
    for func, payload in cases:
        result = func(payload)
        assert result["ok"] is False, func.__name__
        assert "仅支持 Windows" in result["error"], func.__name__


# ---------------------------------------------------------------------------
# clipboard（用 fake pyperclip 验证读写协议；真实剪贴板在 Windows 真机验收）
# ---------------------------------------------------------------------------


def test_clipboard_set_rejects_empty_and_oversized():
    assert _system_clipboard_set({"text": ""})["ok"] is False
    assert _system_clipboard_set({"text": "x" * 10001})["ok"] is False


def test_clipboard_roundtrip_with_fake_pyperclip(monkeypatch):
    store = {"text": ""}
    fake = types.ModuleType("pyperclip")
    fake.copy = lambda text: store.__setitem__("text", text)
    fake.paste = lambda: store["text"]
    monkeypatch.setitem(sys.modules, "pyperclip", fake)

    assert _system_clipboard_set({"text": "你好，剪贴板"})["ok"] is True
    result = _system_clipboard_get({})
    assert result["ok"] is True
    assert result["text"] == "你好，剪贴板"
    assert result["length"] == 6


def test_clipboard_get_returns_error_when_dependency_missing(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def _fake_import(name, *args, **kwargs):
        if name == "pyperclip":
            raise ImportError("no pyperclip")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "pyperclip", raising=False)
    monkeypatch.setattr(builtins, "__import__", _fake_import)

    result = _system_clipboard_get({})
    assert result["ok"] is False
    assert "pyperclip" in result["error"]
