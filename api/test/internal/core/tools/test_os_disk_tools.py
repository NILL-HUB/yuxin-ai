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

    assert policy.is_medium_risk_tool("os_app_mover") is True
    assert policy.always_requires_confirmation("os_app_mover") is True
    assert policy.is_medium_risk_tool("os_disk_defrag") is True
    assert policy.is_high_risk_tool("os_app_mover") is False
    assert policy.is_high_risk_tool("os_disk_defrag") is False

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


def test_app_mover_scan_result_carries_disk_card(monkeypatch):
    """搬家扫描结果带 disk_card：前端渲染候选程序 + 目标盘 + 勾选搬家。"""
    monkeypatch.setattr(
        mover_module,
        "_call_worker",
        lambda payload: {
            "ok": True,
            "op": "scan",
            "source_drive": "C:",
            "drives": [
                {"drive": "C:", "free_bytes": 100, "total_bytes": 200, "is_system_drive": True},
                {"drive": "D:", "free_bytes": 300, "total_bytes": 400, "is_system_drive": False},
            ],
            "candidates": [
                {
                    "name": "Steam",
                    "install_dir": r"C:\Program Files (x86)\Steam",
                    "size_bytes": 1024,
                    "link_state": "none",
                    "running_processes": [],
                },
                {
                    "name": "Photoshop",
                    "install_dir": r"C:\Program Files\Adobe\Photoshop",
                    "size_bytes": 2048,
                    "link_state": "junction_ok",
                    "running_processes": [],
                },
                {
                    "name": "WPS",
                    "install_dir": r"C:\Program Files (x86)\Kingsoft\WPS",
                    "size_bytes": 512,
                    "link_state": "none",
                    "running_processes": [{"pid": 1, "name": "wps.exe"}],
                },
            ],
            "rejected": [{"name": "Docker", "reason": "被系统服务引用"}],
        },
    )

    result = json.loads(OsAppMoverTool()._run(op="scan", source_drive="C:"))
    card = result["disk_card"]

    assert card["kind"] == "mover"
    assert [drive["drive"] for drive in card["drives"]] == ["C:", "D:"]
    steam, photoshop, wps = card["items"]
    assert steam["movable"] is True
    # 已是链接 / 运行中的程序不可勾选，并带原因
    assert photoshop["movable"] is False and "链接" in photoshop["reason"]
    assert wps["movable"] is False and "运行" in wps["reason"]
    assert card["rejected"][0]["name"] == "Docker"


def test_app_mover_move_result_carries_disk_card(monkeypatch):
    monkeypatch.setattr(
        mover_module,
        "_call_worker",
        lambda payload: {
            "ok": True,
            "op": "move",
            "entry": {
                "id": "mv-9",
                "name": "Steam",
                "src": r"C:\Program Files (x86)\Steam",
                "dst": r"D:\软件搬家目录\Steam",
                "size_bytes": 1024,
            },
        },
    )

    result = json.loads(
        OsAppMoverTool()._run(
            op="move",
            install_dir=r"C:\Program Files (x86)\Steam",
            target_root=r"D:\软件搬家目录",
            confirm=True,
        )
    )

    card = result["disk_card"]
    assert card["op"] == "move"
    assert card["result"]["move_id"] == "mv-9"
    assert card["result"]["dst"] == r"D:\软件搬家目录\Steam"


def test_app_mover_list_moves_result_carries_disk_card(monkeypatch):
    monkeypatch.setattr(
        mover_module,
        "_call_worker",
        lambda payload: {
            "ok": True,
            "op": "list_moves",
            "entries": [
                {
                    "id": "mv-1",
                    "name": "绝区零",
                    "src": r"C:\Program Files\miHoYo Launcher",
                    "dst": r"D:\软件搬家目录\miHoYo Launcher",
                    "size_bytes": 999,
                    "status": "moved",
                    "current_link_state": "junction_ok",
                }
            ],
        },
    )

    result = json.loads(OsAppMoverTool()._run(op="list_moves"))
    move = result["disk_card"]["moves"][0]
    assert move["id"] == "mv-1"
    assert move["link_state"] == "junction_ok"


def test_disk_defrag_analyze_result_carries_disk_card(monkeypatch):
    monkeypatch.setattr(
        defrag_module,
        "_call_worker",
        lambda payload: {
            "ok": True,
            "op": "analyze",
            "volume": {"drive": "C:", "total_bytes": 100, "free_bytes": 50, "filesystem": "NTFS"},
            "fragmentation_percent": 12.0,
            "media_type": "ssd",
            "recommendation": "固态盘：建议使用优化",
        },
    )

    result = json.loads(OsDiskDefragTool()._run(op="analyze", drive="C:"))
    card = result["disk_card"]

    assert card["kind"] == "defrag"
    assert card["drive"] == "C:"
    assert card["fragmentation_percent"] == 12.0
    assert card["media_type"] == "ssd"
    assert card["volume"]["filesystem"] == "NTFS"


def test_disk_defrag_needs_admin_card_keeps_hint(monkeypatch):
    monkeypatch.setattr(
        defrag_module,
        "_call_worker",
        lambda payload: {
            "ok": True,
            "op": "analyze",
            "volume": {"drive": "C:"},
            "needs_admin": True,
            "message": "碎片分析需要管理员权限",
        },
    )

    result = json.loads(OsDiskDefragTool()._run(op="analyze", drive="C:"))
    card = result["disk_card"]

    assert card["needs_admin"] is True
    # 无碎片率时保留可操作提示（前端据此禁用「开始优化」）
    assert "管理员" in card["recommendation"]
