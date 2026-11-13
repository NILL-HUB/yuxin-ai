"""GUI 驱动层单测（不依赖真实 adb / 模拟器）：元素树解析、标注、平台路由、审批分级。

真实设备路径由 `api/scripts/gui_smoke.py` 端到端验证；这里守住纯逻辑契约：
- uiautomator 根节点跳过、element_index 与 click 对齐；
- bounds 三种形态归一；
- annotate 在无 PIL/无元素时安全退化；
- 中文输入显式报错而不是静默失败；
- 敏感手机动作必须确认、纯观察动作免确认。
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

# gui_drivers 在 api/scripts 下（worker 的 sys.path[0]）
# 本文件位于 api/test/scripts/ → parents[2] 是 api/
SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from gui_drivers import AdbDriver, AdbError, annotate_png, parse_hierarchy  # noqa: E402

_SAMPLE_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" bounds="[0,0][1080,2400]">
    <node class="android.widget.LinearLayout" clickable="true" bounds="[42,84][1038,273]">
      <node class="android.widget.TextView" text="Search Settings" bounds="[120,140][700,220]" />
    </node>
    <node class="android.widget.EditText" text="" content-desc="输入框" bounds="[100,300][900,380]" />
    <node class="android.widget.Button" text="确定" clickable="true" bounds="[700,1900][980,1980]" />
  </node>
</hierarchy>
"""


def test_parse_hierarchy_skips_root_and_indexes_from_zero():
    elements, tree = parse_hierarchy(_SAMPLE_XML)

    assert elements, "应解析出元素"
    # 根 <hierarchy> 被跳过：第一个元素就是 FrameLayout（不是空节点）
    assert elements[0]["class"] == "android.widget.FrameLayout"
    assert elements[0]["element_index"] == 0
    # element_index 连续且唯一
    assert [item["element_index"] for item in elements] == list(range(len(elements)))
    # 可点击/可编辑/文本都被识别
    assert any(item["clickable"] for item in elements)
    assert any(item["editable"] for item in elements)
    assert any(item["text"] == "Search Settings" for item in elements)
    # tree_markdown 带编号，供模型阅读
    assert "[0]" in tree and "Search Settings" in tree


def test_parse_hierarchy_parses_bounds():
    elements, _ = parse_hierarchy(_SAMPLE_XML)
    search = next(item for item in elements if item["text"] == "Search Settings")
    assert search["bounds"] == [120, 140, 700, 220]


def test_parse_hierarchy_rejects_invalid_xml():
    with pytest.raises(AdbError):
        parse_hierarchy("<hierarchy><node")


def _png_bytes(width: int = 120, height: int = 80) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (255, 255, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_annotate_keeps_size_and_is_safe_without_marks():
    png = _png_bytes()
    # 无元素：原样返回
    assert annotate_png(png, []) == png
    # 有元素：仍是合法 PNG 且尺寸不变
    elements = [
        {"element_index": 3, "bounds": [10, 10, 60, 40], "clickable": True},
        {"element_index": 4, "bounds": {"x": 70, "y": 10, "width": 30, "height": 20}, "text": "OK"},
    ]
    annotated = annotate_png(png, elements)
    from PIL import Image

    with Image.open(io.BytesIO(annotated)) as image:
        assert image.size == (120, 80)


def test_annotate_ignores_non_interactive_elements():
    png = _png_bytes()
    # 没有可交互标记的元素不画（避免把容器/背景框满）
    assert annotate_png(png, [{"element_index": 1, "bounds": [0, 0, 100, 80]}]) == png


def test_driver_capabilities_declares_android_limits():
    caps = AdbDriver(adb_path="adb").capabilities()
    assert caps["platform"] == "android"
    assert "tap" in caps["actions"] and "swipe" in caps["actions"]
    assert caps["supports"]["hotkey"] is False
    assert "capture" in caps["observe"]


def test_driver_rejects_unknown_action_without_touching_device():
    driver = AdbDriver(adb_path="adb")
    driver.list_devices = lambda: [{"serial": "emu-1", "state": "device"}]  # type: ignore[method-assign]
    result = driver.execute([{"action": "hotkey", "keys": ["ctrl", "a"]}], target="android")
    assert result["ok"] is False
    assert "不支持" in (result.get("error") or "")


def test_driver_requires_online_device(monkeypatch):
    driver = AdbDriver(adb_path="adb")
    monkeypatch.setattr(driver, "list_devices", lambda: [])
    result = driver.execute([{"action": "screenshot"}], target="android")
    assert result["ok"] is False
    assert "没有在线的 Android 设备" in (result.get("error") or "")


def test_driver_rejects_non_ascii_text_explicitly():
    driver = AdbDriver(adb_path="adb")
    driver.list_devices = lambda: [{"serial": "emu-1", "state": "device"}]  # type: ignore[method-assign]
    driver._run = lambda *args, **kwargs: ""  # type: ignore[method-assign]
    result = driver.execute([{"action": "type", "text": "中文输入"}], target="android")
    assert result["ok"] is False
    assert "仅支持 ASCII" in (result.get("error") or "")


def test_driver_element_index_without_prior_capture_fails_with_hint():
    driver = AdbDriver(adb_path="adb")
    driver.list_devices = lambda: [{"serial": "emu-1", "state": "device"}]  # type: ignore[method-assign]
    driver._run = lambda *args, **kwargs: ""  # type: ignore[method-assign]
    result = driver.execute([{"action": "tap", "element_index": 9}], target="android")
    assert result["ok"] is False
    assert "capture" in (result.get("error") or "")


def test_and_target_detection_matches_worker_contract():
    from computer_control_worker import _is_android_target, _validate_actions

    assert _is_android_target("android") is True
    assert _is_android_target("android:emulator-5554") is True
    assert _is_android_target("desktop") is False
    assert _is_android_target("") is False

    actions, error = _validate_actions(
        [{"action": "tap", "x": 1, "y": 2}], target="android"
    )
    assert error == "" and actions[0]["action"] == "tap"

    _, error = _validate_actions([{"action": "hotkey"}], target="android")
    assert "不支持的 Android 动作" in error

    # 桌面路径仍走原校验（tap 不是桌面动作）
    _, error = _validate_actions([{"action": "tap", "x": 1, "y": 2}], target="")
    assert error


def test_sensitive_computer_actions_require_confirmation():
    from internal.core.agent.entities.tool_policy_entity import ToolPolicy

    policy = ToolPolicy()
    # 纯观察免确认
    assert policy.requires_confirmation("computer_action", {"actions": [{"action": "capture"}]}) is False
    assert policy.requires_confirmation("computer_action", {"actions": [{"action": "dump"}]}) is False
    # 常规写入进入确认链路（medium）
    assert policy.requires_confirmation("computer_action", {"actions": [{"action": "tap", "x": 1, "y": 2}]}) is True
    # 敏感动作即使混在观察动作里也必须确认
    assert policy.requires_confirmation(
        "computer_action",
        {"actions": [{"action": "capture"}, {"action": "dial", "number": "10086"}]},
    ) is True
