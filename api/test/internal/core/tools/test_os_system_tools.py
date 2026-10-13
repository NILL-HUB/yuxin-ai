"""host_os 系统类工具测试（os_system_inspect / os_clipboard / os_notify）。

三者同批交付、共用 /system 端点契约（_call_worker + purpose），故合并一个文件：
覆盖「未配置桌面端时的统一引导文案」「payload 组装」「工厂上下文绑定」。
真实调用由 worker 侧测试与 Windows 真机验收覆盖。
"""

import importlib
import json

from internal.core.tools.builtin_tools.providers.host_os.os_clipboard import OsClipboardTool
from internal.core.tools.builtin_tools.providers.host_os.os_notify import OsNotifyTool
from internal.core.tools.builtin_tools.providers.host_os.os_system_inspect import (
    OsSystemInspectTool,
)
from internal.core.tools.builtin_tools.providers.host_os import (
    os_clipboard,
    os_notify,
    os_system_inspect,
)


inspect_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.host_os.os_system_inspect"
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
# 工厂上下文绑定（requester/device_id/session_id 由平台装配期注入）
# ---------------------------------------------------------------------------


def test_factories_bind_context_kwargs():
    tools = [
        os_system_inspect(requester="acct-1", device_id="dev-1", session_id="sess-1"),
        os_clipboard(requester="acct-1", device_id="dev-1", session_id="sess-1"),
        os_notify(requester="acct-1", device_id="dev-1", session_id="sess-1"),
    ]
    for tool in tools:
        assert tool.requester == "acct-1"
        assert tool.device_id == "dev-1"
        assert tool.session_id == "sess-1"
