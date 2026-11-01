"""ExecutionTarget：会话位置 -> 云端/设备的唯一事实源。"""

from types import SimpleNamespace

from internal.entity.execution_target_entity import ExecutionTarget


def test_execution_target_from_conversation_treats_null_as_cloud():
    target = ExecutionTarget.from_conversation(
        SimpleNamespace(desktop_device_id=None)
    )

    assert target.is_cloud is True
    assert target.is_device is False
    assert target.device_id == ""


def test_execution_target_from_conversation_keeps_explicit_device():
    target = ExecutionTarget.from_conversation(
        SimpleNamespace(desktop_device_id=" device-1 ")
    )

    assert target.is_cloud is False
    assert target.is_device is True
    assert target.device_id == "device-1"


def test_execution_target_empty_device_falls_back_to_cloud():
    target = ExecutionTarget.device("  ")

    assert target.is_cloud is True
    assert target.device_id == ""
