"""host_os 系统类工具测试（os_system_inspect / os_clipboard / os_notify）。

三者同批交付、共用 /system 端点契约（_call_worker + purpose），故合并一个文件：
覆盖「未配置桌面端时的统一引导文案」「payload 组装」「工厂上下文绑定」。
真实调用由 worker 侧测试与 Windows 真机验收覆盖。
"""

import importlib
import json

from internal.core.tools.builtin_tools.providers.host_os.os_clipboard import OsClipboardTool
from internal.core.tools.builtin_tools.providers.host_os.os_notify import OsNotifyTool
from internal.core.tools.builtin_tools.providers.host_os.os_system_control import (
    OsSystemControlTool,
)
from internal.core.tools.builtin_tools.providers.host_os.os_system_inspect import (
    OsSystemInspectTool,
)
from internal.core.tools.builtin_tools.providers.host_os import (
    os_clipboard,
    os_notify,
    os_system_control,
    os_system_inspect,
)


inspect_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.host_os.os_system_inspect"
)
control_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.host_os.os_system_control"
)
clipboard_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.host_os.os_clipboard"
)
notify_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.host_os.os_notify"
)


def _clear_worker_env(monkeypatch):
    monkeypatch.delenv("OS_AUTOMATION_URL", raising=False)
    monkeypatch.delenv("OS_AUTOMATION_TOKEN", raising=False)


# ---------------------------------------------------------------------------
# 未配置桌面端：统一引导文案（不暴露内部 env 名）
# ---------------------------------------------------------------------------


def test_tools_return_desktop_unavailable_message_when_not_configured(monkeypatch):
    _clear_worker_env(monkeypatch)

    assert "桌面客户端" in json.loads(OsSystemInspectTool()._run(op="process_list"))["error"]
    assert "桌面客户端" in json.loads(OsClipboardTool()._run(mode="get"))["error"]
    assert "桌面客户端" in json.loads(OsNotifyTool()._run(message="hi"))["error"]
    assert "桌面客户端" in json.loads(
        OsSystemControlTool()._run(op="process_kill", pid=1)
    )["error"]


# ---------------------------------------------------------------------------
# payload 组装
# ---------------------------------------------------------------------------


def test_system_inspect_passes_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True, "processes": [], "total": 0}

    monkeypatch.setattr(inspect_module, "_call_worker", fake_call_worker)

    result = json.loads(
        OsSystemInspectTool()._run(op="process_list", sort_by="cpu", limit=10, name_filter="chrome")
    )

    assert result["ok"] is True
    assert captured["op"] == "process_list"
    assert captured["sort_by"] == "cpu"
    assert captured["limit"] == 10
    assert captured["name_filter"] == "chrome"


def test_system_inspect_registry_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True, "exists": True, "value": "x", "type": "REG_SZ"}

    monkeypatch.setattr(inspect_module, "_call_worker", fake_call_worker)

    OsSystemInspectTool()._run(
        op="registry_get",
        hive="HKLM",
        path="Software\\Demo",
        name="InstallDir",
    )

    assert captured["op"] == "registry_get"
    assert captured["hive"] == "HKLM"
    assert captured["path"] == "Software\\Demo"
    assert captured["name"] == "InstallDir"


def test_clipboard_payloads(monkeypatch):
    captured = []

    def fake_call_worker(payload):
        captured.append(dict(payload))
        return {"ok": True}

    monkeypatch.setattr(clipboard_module, "_call_worker", fake_call_worker)

    OsClipboardTool()._run(mode="get")
    OsClipboardTool()._run(mode="set", text="整理好的内容")

    assert captured[0]["op"] == "clipboard_get"
    assert captured[1]["op"] == "clipboard_set"
    assert captured[1]["text"] == "整理好的内容"


def test_clipboard_invalid_mode_returns_error(monkeypatch):
    monkeypatch.setattr(clipboard_module, "_call_worker", lambda payload: {"ok": True})

    result = json.loads(OsClipboardTool()._run(mode="drop"))

    assert result["ok"] is False
    assert "get/set" in result["error"]


def test_notify_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True}

    monkeypatch.setattr(notify_module, "_call_worker", fake_call_worker)

    OsNotifyTool()._run(title="导出完成", message="报表已保存到桌面")

    assert captured["op"] == "notify"
    assert captured["title"] == "导出完成"
    assert captured["message"] == "报表已保存到桌面"


# ---------------------------------------------------------------------------
# os_system_control payload 组装
# ---------------------------------------------------------------------------


def test_system_control_process_kill_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True, "killed": []}

    monkeypatch.setattr(control_module, "_call_worker", fake_call_worker)

    OsSystemControlTool()._run(op="process_kill", pid=1234, force=True)

    assert captured["op"] == "process_kill"
    assert captured["pid"] == 1234
    assert captured["name"] == ""
    assert captured["force"] is True


def test_system_control_process_kill_by_name_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True, "killed": []}

    monkeypatch.setattr(control_module, "_call_worker", fake_call_worker)

    OsSystemControlTool()._run(op="process_kill", process_name="chrome.exe")

    assert captured["pid"] is None
    assert captured["name"] == "chrome.exe"
    assert captured["force"] is False


def test_system_control_registry_set_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True}

    monkeypatch.setattr(control_module, "_call_worker", fake_call_worker)

    OsSystemControlTool()._run(
        op="registry_set",
        hive="HKCU",
        path="Software\\Demo",
        value_name="Theme",
        value=1,
        value_type="REG_DWORD",
    )

    assert captured["op"] == "registry_set"
    assert captured["hive"] == "HKCU"
    assert captured["path"] == "Software\\Demo"
    assert captured["name"] == "Theme"
    assert captured["value"] == 1
    assert captured["type"] == "REG_DWORD"


def test_system_control_registry_delete_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True}

    monkeypatch.setattr(control_module, "_call_worker", fake_call_worker)

    OsSystemControlTool()._run(op="registry_delete", path="Software\\Demo", value_name="Theme")

    assert captured["op"] == "registry_delete"
    assert captured["name"] == "Theme"
    assert "value" not in captured
    assert "type" not in captured


def test_system_control_invalid_op_returns_error(monkeypatch):
    monkeypatch.setattr(control_module, "_call_worker", lambda payload: {"ok": True})

    result = json.loads(OsSystemControlTool()._run(op="rm_rf"))

    assert result["ok"] is False
    assert "process_kill" in result["error"]


# ---------------------------------------------------------------------------
# 工厂上下文绑定（requester/device_id/session_id 由平台装配期注入）
# ---------------------------------------------------------------------------


def test_factories_bind_context_kwargs():
    tools = [
        os_system_inspect(requester="acct-1", device_id="dev-1", session_id="sess-1"),
        os_system_control(requester="acct-1", device_id="dev-1", session_id="sess-1"),
        os_clipboard(requester="acct-1", device_id="dev-1", session_id="sess-1"),
        os_notify(requester="acct-1", device_id="dev-1", session_id="sess-1"),
    ]
    for tool in tools:
        assert tool.requester == "acct-1"
        assert tool.device_id == "dev-1"
        assert tool.session_id == "sess-1"
