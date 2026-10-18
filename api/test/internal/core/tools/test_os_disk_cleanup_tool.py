"""os_disk_cleanup 工具单测：payload 映射、观察动作豁免与 worker 路由。"""

import importlib
import json
import urllib.request

from internal.core.agent.entities.tool_policy_entity import ToolPolicy
from internal.core.tools.builtin_tools.providers.host_os.os_disk_cleanup import (
    OsDiskCleanupTool,
)


module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.host_os.os_disk_cleanup"
)


def test_disk_cleanup_rejects_unknown_op():
    result = json.loads(OsDiskCleanupTool()._run(op="wipe"))
    assert result["ok"] is False
    assert "list/scan/clean" in result["error"]


def test_disk_cleanup_passes_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True, "deleted_files": 3, "deleted_bytes": 1024}

    monkeypatch.setattr(module, "_call_worker", fake_call_worker)

    result = json.loads(
        OsDiskCleanupTool()._run(
            op="clean",
            categories=["user_temp", "browser_cache"],
            min_age_hours=48,
            max_files=5000,
            confirm=True,
            task_id="task-9",
            requester="acc-1",
        )
    )

    assert result["ok"] is True
    assert captured["op"] == "clean"
    assert captured["categories"] == ["user_temp", "browser_cache"]
    assert captured["min_age_hours"] == 48
    assert captured["max_files"] == 5000
    assert captured["confirm"] is True
    assert captured["task_id"] == "task-9"
    assert captured["requester"] == "acc-1"


def test_disk_cleanup_defaults_confirm_false(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True}

    monkeypatch.setattr(module, "_call_worker", fake_call_worker)

    json.loads(OsDiskCleanupTool()._run(op="scan"))

    assert captured["op"] == "scan"
    assert captured["confirm"] is False
    assert captured["categories"] == []
    assert captured["min_age_hours"] == 0


def test_disk_cleanup_uses_cleanup_endpoint(monkeypatch):
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://127.0.0.1:9876")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "bridge-token")
    captured = {}

    class _FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"ok":true,"op":"list","categories":[]}'

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["auth"] = request.headers.get("Authorization")
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    result = json.loads(OsDiskCleanupTool()._run(op="list"))

    assert result["ok"] is True
    assert captured["url"] == "http://127.0.0.1:9876/cleanup"
    assert captured["auth"] == "Bearer bridge-token"


def test_disk_cleanup_policy_scan_is_free_clean_requires_confirmation():
    policy = ToolPolicy()

    assert policy.is_high_risk_tool("os_disk_cleanup") is True
    # list/scan 为只读观察动作：免确认
    assert policy.requires_confirmation("os_disk_cleanup", {"op": "list"}) is False
    assert policy.requires_confirmation("os_disk_cleanup", {"op": "scan"}) is False
    # clean 永久删除：必须确认
    assert policy.requires_confirmation("os_disk_cleanup", {"op": "clean"}) is True
    # 缺省（无入参）按高风险处理
    assert policy.requires_confirmation("os_disk_cleanup", None) is True
