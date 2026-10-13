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


# ---------------------------------------------------------------------------
# 终止进程：守卫（fail-closed）与真跑（容器内可用）
# ---------------------------------------------------------------------------


def test_process_kill_block_reason_protects_system_processes():
    from scripts.os_automation_worker import _process_kill_block_reason

    assert _process_kill_block_reason(0, "x")
    assert _process_kill_block_reason(4, "System")
    assert _process_kill_block_reason(os.getpid(), "python")
    assert _process_kill_block_reason(os.getppid(), "bash")
    assert _process_kill_block_reason(1234, "csrss.exe")
    assert _process_kill_block_reason(1234, "LSASS.EXE")
    assert _process_kill_block_reason(1234, "chrome.exe") == ""


def test_registry_write_guard_uses_path_segments():
    from scripts.os_automation_worker import _registry_write_block_reason

    # 放行：HKCU 非敏感段、HKLM\Software（含 Samsung——段精确匹配不误伤 "sam"）
    assert _registry_write_block_reason("HKCU", "Software\\Demo") == ""
    assert _registry_write_block_reason("HKLM", "Software\\Demo") == ""
    assert _registry_write_block_reason("HKLM", "Software\\Samsung\\Config") == ""
    # 拒绝：敏感路径段
    assert _registry_write_block_reason(
        "HKCU", "Software\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon"
    )
    assert _registry_write_block_reason("HKLM", "SAM\\SAM")
    assert _registry_write_block_reason("HKLM", "Software\\Policies")
    assert _registry_write_block_reason(
        "HKLM", "Software\\Microsoft\\Windows\\CurrentVersion\\Image File Execution Options"
    )
    # 拒绝：HKLM 非 Software 子树
    assert _registry_write_block_reason("HKLM", "SYSTEM\\CurrentControlSet\\Services")
    # 拒绝：非法 hive / 空路径
    assert _registry_write_block_reason("HKXX", "Software")
    assert _registry_write_block_reason("HKCU", "")


def test_system_process_kill_blocks_self():
    from scripts.os_automation_worker import _system_process_kill

    result = _system_process_kill({"pid": os.getpid()})

    assert result["ok"] is False
    assert result["blocked"] is True
    assert result["blocked_targets"][0]["pid"] == os.getpid()


def test_system_process_kill_kills_child_process():
    import subprocess

    from scripts.os_automation_worker import _system_process_kill

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        result = _system_process_kill({"pid": child.pid, "force": True})
        assert result["ok"] is True
        assert result["killed"][0]["pid"] == child.pid
        child.wait(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()


def test_system_process_kill_missing_pid_returns_error():
    from scripts.os_automation_worker import _system_process_kill

    result = _system_process_kill({"pid": 99999999})
    assert result["ok"] is False
    assert "不存在" in result["error"]


@pytest.mark.skipif(os.name == "nt", reason="平台守卫仅在非 Windows 生效")
def test_registry_write_ops_return_guard_on_non_windows():
    from scripts.os_automation_worker import _system_registry_delete, _system_registry_set

    for func, payload in (
        (_system_registry_set, {"path": "Software\\Demo", "name": "X", "value": "1"}),
        (_system_registry_delete, {"path": "Software\\Demo", "name": "X"}),
    ):
        result = func(payload)
        assert result["ok"] is False, func.__name__
        assert "仅支持 Windows" in result["error"], func.__name__
