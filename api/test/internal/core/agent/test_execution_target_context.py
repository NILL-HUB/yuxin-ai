"""执行目标上下文：设备专属工具派发守卫。"""

from internal.core.agent.execution_target_context import (
    current_execution_target,
    device_target_or_error,
    reset_execution_target,
    set_execution_target,
)
from internal.entity.execution_target_entity import ExecutionTarget


def test_context_defaults_to_legacy_none():
    assert current_execution_target() is None


def test_cloud_target_blocks_device_only_dispatch():
    token = set_execution_target(ExecutionTarget.cloud())
    try:
        device_id, error = device_target_or_error()
    finally:
        reset_execution_target(token)

    assert device_id == ""
    assert error is not None
    assert error["error_code"] == "device_required"
    assert error["hard_stop"] is True


def test_device_target_returns_selected_device():
    token = set_execution_target(ExecutionTarget.device("device-1"))
    try:
        device_id, error = device_target_or_error()
    finally:
        reset_execution_target(token)

    assert device_id == "device-1"
    assert error is None


def test_legacy_no_target_allows_default_resolution():
    device_id, error = device_target_or_error()

    assert device_id == ""
    assert error is None
