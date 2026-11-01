"""worker_client：云端/设备执行目标下的解析策略。"""

from internal.core.agent.execution_target_context import (
    reset_execution_target,
    set_execution_target,
)
from internal.core.tools.builtin_tools.providers import worker_client
from internal.entity.execution_target_entity import ExecutionTarget


def _run_with_target(target, *, purpose, payload=None, **kwargs):
    token = set_execution_target(target)
    try:
        return worker_client.resolve_direct_worker(
            payload or {"requester": "account-1"},
            purpose=purpose,
            **kwargs,
        )
    finally:
        reset_execution_target(token)


def test_cloud_browser_uses_static_container_worker(monkeypatch):
    monkeypatch.setattr(
        "internal.service.desktop_bridge_resolver.resolve_desktop_bridge",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "internal.service.tool_credential_resolver.get_tool_credential",
        lambda name: {
            "BROWSER_AUTOMATION_URL": "http://browser-worker:8766",
            "BROWSER_AUTOMATION_TOKEN": "token",
        }.get(name, ""),
    )

    target, token = _run_with_target(
        ExecutionTarget.cloud(),
        purpose="/browser",
        payload={"device_id": ""},
        static_url_env="BROWSER_AUTOMATION_URL",
        static_token_env="BROWSER_AUTOMATION_TOKEN",
    )

    assert target.endswith("/browser")
    assert token == "token"


def test_cloud_os_tool_requires_explicit_device(monkeypatch):
    monkeypatch.setattr(
        "internal.service.desktop_bridge_resolver.resolve_desktop_bridge",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("云端本机工具不得解析桌面 bridge")
        ),
    )

    result = _run_with_target(
        ExecutionTarget.cloud(),
        purpose="/exec",
        payload={"device_id": ""},
    )

    assert isinstance(result, dict)
    assert result["ok"] is False
    assert result["error_code"] == "device_required"
    assert result["hard_stop"] is True
    assert result["fallback_forbidden"]


def test_device_target_offline_does_not_fall_back_to_static(monkeypatch):
    monkeypatch.setattr(
        "internal.service.desktop_bridge_resolver.resolve_desktop_bridge",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "internal.service.tool_credential_resolver.get_tool_credential",
        lambda name: (_ for _ in ()).throw(
            AssertionError("设备离线不得回退静态 worker")
        ),
    )

    result = _run_with_target(
        ExecutionTarget.device("device-1"),
        purpose="/browser",
        payload={"device_id": ""},
    )

    assert isinstance(result, dict)
    assert result["error_code"] == "desktop_offline"
    assert "device-1" not in str(result["error"])  # 统一文案，不泄露内部 id


def test_device_target_online_uses_selected_device(monkeypatch):
    monkeypatch.setattr(
        "internal.service.desktop_bridge_resolver.resolve_desktop_bridge",
        lambda account_id, *, purpose, device_id: (
            "http://device-1",
            "device-token",
        )
        if device_id == "device-1"
        else None,
    )

    target, token = _run_with_target(
        ExecutionTarget.device("device-1"),
        purpose="/control",
        payload={"device_id": ""},
    )

    assert target == "http://device-1/control"
    assert token == "device-token"


def test_legacy_without_target_keeps_static_fallback(monkeypatch):
    monkeypatch.setattr(
        "internal.service.desktop_bridge_resolver.resolve_desktop_bridge",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "internal.service.tool_credential_resolver.get_tool_credential",
        lambda name: {
            "OS_AUTOMATION_URL": "http://legacy-os",
            "OS_AUTOMATION_TOKEN": "legacy-token",
        }.get(name, ""),
    )

    target, token = worker_client.resolve_direct_worker(
        {"requester": "account-1", "device_id": ""},
        purpose="/exec",
    )

    assert target == "http://legacy-os/exec"
    assert token == "legacy-token"
