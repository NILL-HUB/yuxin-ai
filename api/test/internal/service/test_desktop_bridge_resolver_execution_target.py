"""desktop bridge resolver：执行目标注入后禁止云端隐式选设备。"""

from uuid import uuid4

from internal.core.agent.execution_target_context import (
    reset_execution_target,
    set_execution_target,
)
from internal.entity.execution_target_entity import ExecutionTarget
from internal.service import desktop_bridge_resolver
from internal.service.desktop_device_service import DesktopDeviceService


def _with_target(target):
    token = set_execution_target(target)
    return token


def _reset(token):
    reset_execution_target(token)


def test_cloud_target_skips_default_device_resolution(monkeypatch):
    calls = []
    monkeypatch.setattr(
        DesktopDeviceService,
        "resolve_bridge",
        lambda self, account_id: calls.append(account_id) or ("http://device", "token"),
    )
    token = _with_target(ExecutionTarget.cloud())
    try:
        resolved = desktop_bridge_resolver.resolve_desktop_bridge(
            uuid4(), purpose="/browser"
        )
    finally:
        _reset(token)

    assert resolved is None
    assert calls == []


def test_device_target_uses_selected_device_only(monkeypatch):
    calls = []
    monkeypatch.setattr(
        DesktopDeviceService,
        "resolve_bridge_for",
        lambda self, account_id, device_id: calls.append(device_id)
        or ("http://device", "token"),
    )
    monkeypatch.setattr(
        DesktopDeviceService,
        "resolve_bridge",
        lambda self, account_id: (_ for _ in ()).throw(
            AssertionError("设备目标不得走默认设备解析")
        ),
    )
    token = _with_target(ExecutionTarget.device("device-1"))
    try:
        resolved = desktop_bridge_resolver.resolve_desktop_bridge(
            uuid4(), purpose="/browser"
        )
    finally:
        _reset(token)

    assert resolved == ("http://device", "token")
    assert calls == ["device-1"]


def test_device_target_rejects_different_explicit_device(monkeypatch):
    monkeypatch.setattr(
        DesktopDeviceService,
        "resolve_bridge_for",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("目标不一致时不得解析")
        ),
    )
    token = _with_target(ExecutionTarget.device("device-1"))
    try:
        resolved = desktop_bridge_resolver.resolve_desktop_bridge(
            uuid4(), purpose="/browser", device_id="device-2"
        )
    finally:
        _reset(token)

    assert resolved is None


def test_legacy_without_target_keeps_default_resolution(monkeypatch):
    calls = []
    monkeypatch.setattr(
        DesktopDeviceService,
        "resolve_bridge",
        lambda self, account_id: calls.append(account_id) or ("http://legacy", "token"),
    )

    resolved = desktop_bridge_resolver.resolve_desktop_bridge(
        uuid4(), purpose="/browser"
    )

    assert resolved == ("http://legacy", "token")
    assert len(calls) == 1


def test_cloud_target_allows_explicit_resource_device(monkeypatch):
    calls = []
    monkeypatch.setattr(
        DesktopDeviceService,
        "resolve_bridge_for",
        lambda self, account_id, device_id: calls.append(device_id)
        or ("http://resource-device", "token"),
    )
    token = _with_target(ExecutionTarget.cloud())
    try:
        resolved = desktop_bridge_resolver.resolve_desktop_bridge(
            uuid4(), purpose="/localfile", device_id="device-9"
        )
    finally:
        _reset(token)

    assert resolved == ("http://resource-device", "token")
    assert calls == ["device-9"]
