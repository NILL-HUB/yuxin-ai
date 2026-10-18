"""os_app_mover / os_disk_defrag 工具单测：payload 映射、端点路由与策略分档。"""

import importlib
import json
import urllib.request

from internal.core.agent.entities.tool_policy_entity import ToolPolicy
from internal.core.tools.builtin_tools.providers.host_os.os_app_mover import OsAppMoverTool
from internal.core.tools.builtin_tools.providers.host_os.os_disk_defrag import OsDiskDefragTool


mover_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.host_os.os_app_mover"
)
defrag_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.host_os.os_disk_defrag"
)


def test_app_mover_rejects_unknown_op():
    result = json.loads(OsAppMoverTool()._run(op="copy"))
    assert result["ok"] is False
    assert "list_drives/scan/move/rollback/list_moves" in result["error"]


def test_app_mover_passes_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True, "entry": {"id": "mv-1"}}

    monkeypatch.setattr(mover_module, "_call_worker", fake_call_worker)

    result = json.loads(
        OsAppMoverTool()._run(
            op="move",
            install_dir=r"C:\Program Files\CoolApp",
            target_root=r"D:\软件搬家目录",
            name="CoolApp",
            size_bytes=1234,
            confirm=True,
            task_id="task-1",
            requester="acc-1",
        )
    )

    assert result["ok"] is True
    assert captured["op"] == "move"
    assert captured["install_dir"] == r"C:\Program Files\CoolApp"
    assert captured["target_root"] == r"D:\软件搬家目录"
    assert captured["size_bytes"] == 1234
    assert captured["confirm"] is True


def test_app_mover_defaults_confirm_false(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True}

    monkeypatch.setattr(mover_module, "_call_worker", fake_call_worker)
    json.loads(OsAppMoverTool()._run(op="scan", source_drive="C:"))

    assert captured["op"] == "scan"
    assert captured["confirm"] is False
    assert captured["source_drive"] == "C:"


def test_app_mover_uses_mover_endpoint(monkeypatch):
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://127.0.0.1:9876")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "bridge-token")
    captured = {}

    class _FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"ok":true,"op":"list_moves","entries":[]}'

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["auth"] = request.headers.get("Authorization")
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    result = json.loads(OsAppMoverTool()._run(op="list_moves"))

    assert result["ok"] is True
    assert captured["url"] == "http://127.0.0.1:9876/mover"
    assert captured["auth"] == "Bearer bridge-token"


def test_disk_defrag_rejects_unknown_op():
    result = json.loads(OsDiskDefragTool()._run(op="trim"))
    assert result["ok"] is False
    assert "list_volumes/analyze/optimize/status" in result["error"]


def test_disk_defrag_passes_payload_and_endpoint(monkeypatch):
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://127.0.0.1:9876")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "bridge-token")
    captured = {}

    class _FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"ok":true,"op":"optimize"}'

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    result = json.loads(OsDiskDefragTool()._run(op="optimize", drive="D:", mode="defrag", confirm=True))

    assert result["ok"] is True
    assert captured["url"] == "http://127.0.0.1:9876/defrag"
    assert captured["body"]["mode"] == "defrag"
    assert captured["body"]["confirm"] is True
    assert captured["body"]["drive"] == "D:"


def test_disk_tools_policy_observation_ops_are_free():
    policy = ToolPolicy()

    assert policy.is_high_risk_tool("os_app_mover") is True
    assert policy.is_high_risk_tool("os_disk_defrag") is True

    # 只读观察动作免确认
    assert policy.requires_confirmation("os_app_mover", {"op": "scan"}) is False
    assert policy.requires_confirmation("os_app_mover", {"op": "list_drives"}) is False
    assert policy.requires_confirmation("os_app_mover", {"op": "list_moves"}) is False
    assert policy.requires_confirmation("os_disk_defrag", {"op": "analyze"}) is False
    assert policy.requires_confirmation("os_disk_defrag", {"op": "status"}) is False

    # 写动作必须确认
    assert policy.requires_confirmation("os_app_mover", {"op": "move"}) is True
    assert policy.requires_confirmation("os_app_mover", {"op": "rollback"}) is True
    assert policy.requires_confirmation("os_disk_defrag", {"op": "optimize"}) is True
