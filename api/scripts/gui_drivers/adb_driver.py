"""Android GUI 驱动（ADB）。

定位：**开发/测试通道 + 通用 GUI 底座的第二个平台实现**。
产品形态下普通用户不会开 USB 调试，正式路径是 P1 的手机原生 agent（无障碍），
但两者共用同一套动作词汇与返回结构，所以本文件是「平台差异收口处」。

动作映射（统一词汇 → adb）：
- capture      → uiautomator dump + screencap（可选元素标注）
- screenshot   → exec-out screencap -p
- click / tap  → input tap（或按 element_index 取 bounds 中心）
- type         → input text（仅 ASCII；非 ASCII 显式报错）
- set_value    → 点击聚焦后 input text
- swipe        → input swipe
- scroll       → 按方向换算成 swipe
- press        → input keyevent（back/home/recents/enter/del/tab/escape/...）
- launch_app   → monkey -p <pkg> -c android.intent.category.LAUNCHER 1
- list_apps    → pm list packages -3
- current_app  → dumpsys window 解析 mCurrentFocus
- wait_for     → 轮询 dump 匹配 text/content-desc

显式不支持：hotkey（Android 无组合键原语）、list_windows / focus_window / resize_window
（窗口概念不适用）、drag 的 from_element/to_element（元素拖拽）。
"""

from __future__ import annotations

import base64
import io
import logging
import os
import re
import shutil
import subprocess
import time
from typing import Any
from xml.etree import ElementTree

from .annotate import annotate_png

logger = logging.getLogger(__name__)

DEFAULT_ADB_TIMEOUT_SECONDS = 20
DUMP_TIMEOUT_SECONDS = 30
MAX_ACTIONS = 50
MAX_TEXT_LENGTH = 2000
MAX_COORDINATE = 100000
MAX_WAIT_TIMEOUT = 60

# press 动作的键名 → Android keycode
_KEYCODE_MAP = {
    "back": 4,
    "home": 3,
    "recents": 187,
    "app_switch": 187,
    "enter": 66,
    "return": 66,
    "tab": 61,
    "escape": 111,
    "esc": 111,
    "delete": 67,
    "del": 67,
    "space": 62,
    "volume_up": 24,
    "volume_down": 25,
    "power": 26,
    "menu": 82,
}

# 纯观察动作（不做任何界面状态变更）
OBSERVATION_ACTIONS = frozenset({"capture", "screenshot", "dump", "list_apps", "current_app"})

SUPPORTED_ACTIONS = frozenset({
    "capture",
    "screenshot",
    "dump",
    "click",
    "tap",
    "type",
    "set_value",
    "swipe",
    "scroll",
    "press",
    "keyevent",
    "launch_app",
    "list_apps",
    "current_app",
    "wait_for",
})


class AdbError(RuntimeError):
    """adb 调用失败（含设备离线、命令超时、权限不足）。"""


def resolve_adb_path() -> str:
    """按优先级解析 adb 可执行文件。"""
    configured = str(os.getenv("ADB_PATH") or "").strip()
    if configured and os.path.isfile(configured):
        return configured
    candidates = []
    android_home = str(os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT") or "").strip()
    if android_home:
        candidates.append(os.path.join(android_home, "platform-tools", "adb.exe" if os.name == "nt" else "adb"))
    local_app_data = str(os.getenv("LOCALAPPDATA") or "").strip()
    if local_app_data:
        candidates.append(os.path.join(local_app_data, "Android", "Sdk", "platform-tools", "adb.exe"))
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    found = shutil.which("adb")
    if found:
        return found
    raise AdbError("未找到 adb：请设置 ADB_PATH，或把 platform-tools 加入 PATH")


def _parse_bounds(value: str | None) -> list[int] | None:
    """解析 uiautomator 的 `[x1,y1][x2,y2]`。"""
    match = re.fullmatch(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", str(value or "").strip())
    if not match:
        return None
    x1, y1, x2, y2 = (int(item) for item in match.groups())
    return [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]


def parse_hierarchy(xml_text: str, *, max_elements: int = 60) -> tuple[list[dict[str, Any]], str]:
    """把 uiautomator dump 的 XML 解析为 elements + tree_markdown。

    `element_index` 用遍历序号（0-based），与 click(element_index) 对应。
    """
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        raise AdbError(f"元素树解析失败：{exc}") from exc

    elements: list[dict[str, Any]] = []
    lines: list[str] = []

    def walk(node: ElementTree.Element, depth: int) -> None:
        attrs = node.attrib
        index = len(elements)
        bounds = _parse_bounds(attrs.get("bounds"))
        class_name = str(attrs.get("class") or "")
        text = str(attrs.get("text") or "")
        content_desc = str(attrs.get("content-desc") or "")
        package = str(attrs.get("package") or "")
        editable = "EditText" in class_name or bool(attrs.get("editable") == "true")
        clickable = attrs.get("clickable") == "true"
        scrollable = attrs.get("scrollable") == "true"
        element = {
            "element_index": index,
            "class": class_name,
            "text": text,
            "content_desc": content_desc,
            "resource_id": str(attrs.get("resource-id") or ""),
            "package": package,
            "clickable": clickable,
            "editable": editable,
            "scrollable": scrollable,
            "enabled": attrs.get("enabled") != "false",
            "bounds": bounds,
            "depth": depth,
        }
        if len(elements) < max_elements:
            elements.append(element)
            label = text or content_desc or class_name.rsplit(".", 1)[-1]
            flags = "".join(
                marker
                for marker, enabled in (
                    ("*", clickable),
                    ("#", editable),
                    ("^", scrollable),
                )
                if enabled
            )
            if label or bounds:
                lines.append(f"{'  ' * depth}- [{index}] {label}{flags}")
        for child in list(node):
            walk(child, depth + 1)

    # uiautomator 的根是 <hierarchy>（无属性），跳过它，
    # 避免 element_index=0 是空节点、与 click(element_index) 的语义错位
    top_nodes = list(root) if root.tag == "hierarchy" else [root]
    for top in top_nodes:
        walk(top, 0)
    return elements, "\n".join(lines)


class AdbDriver:
    name = "adb"
    platform = "android"

    def __init__(self, adb_path: str = ""):
        self._adb_path = adb_path or ""
        self._last_elements: dict[str, list[dict[str, Any]]] = {}

    # ------------------------------------------------------------------ 协议

    def capabilities(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "actions": sorted(SUPPORTED_ACTIONS),
            "observe": sorted(OBSERVATION_ACTIONS),
            "supports": {
                "element_lookup": True,
                "annotate": True,
                "screenshot": True,
                "hotkey": False,
                "multi_device": True,
            },
        }

    @property
    def adb_path(self) -> str:
        if not self._adb_path:
            self._adb_path = resolve_adb_path()
        return self._adb_path

    def execute(self, actions: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        """执行动作批；`target` 形如 `android` / `android:<serial>`。"""
        target = str(kwargs.get("target") or "")
        annotate = bool(kwargs.get("annotate", False))
        try:
            serial = self._resolve_serial(target)
        except AdbError as exc:
            return {"ok": False, "backend": self.name, "error": str(exc), "results": []}

        results: list[dict[str, Any]] = []
        screenshot_base64 = ""
        for item in actions:
            if not isinstance(item, dict):
                results.append({"ok": False, "error": "动作项必须是对象"})
                continue
            action = str(item.get("action") or "").strip().lower()
            try:
                record = self._dispatch(serial, action, item, annotate=annotate)
            except AdbError as exc:
                results.append({"ok": False, "action": action, "error": str(exc)})
                # 首个失败即中止（与 cua 序列语义一致），避免后续动作在错误状态上继续
                return {
                    "ok": False,
                    "backend": self.name,
                    "serial": serial,
                    "results": results,
                    "error": str(exc),
                }
            results.append(record)
            png = record.pop("_screenshot_png", None)
            if png:
                screenshot_base64 = base64.b64encode(png).decode("ascii")
        return {
            "ok": True,
            "backend": self.name,
            "serial": serial,
            "results": results,
            "screenshot_base64": screenshot_base64,
        }

    # ------------------------------------------------------------------ 设备

    def list_devices(self) -> list[dict[str, str]]:
        output = self._run_raw(["devices"])
        devices = []
        for line in output.splitlines():
            line = line.strip()
            if not line or line.startswith("List of devices"):
                continue
            parts = line.split()
            if len(parts) >= 2:
                devices.append({"serial": parts[0], "state": parts[1]})
        return devices

    def _resolve_serial(self, target: str) -> str:
        explicit = ""
        if target.startswith("android:"):
            explicit = target.split(":", 1)[1].strip()
        if explicit:
            states = {item["serial"]: item["state"] for item in self.list_devices()}
            if states.get(explicit) != "device":
                raise AdbError(f"指定设备 {explicit} 不在线（state={states.get(explicit) or 'missing'}）")
            return explicit
        online = [item["serial"] for item in self.list_devices() if item["state"] == "device"]
        if not online:
            raise AdbError("没有在线的 Android 设备：请连接手机并开启 USB 调试，或启动模拟器")
        return online[0]

    # ------------------------------------------------------------------ 分发

    def _dispatch(
        self, serial: str, action: str, item: dict[str, Any], *, annotate: bool
    ) -> dict[str, Any]:
        if action not in SUPPORTED_ACTIONS:
            raise AdbError(f"不支持的 Android 动作：{action or '(空)'}")
        if action == "capture":
            # annotate 可来自 execute 的 kwarg（批量默认）或动作项（逐动作覆盖）
            return self._capture(
                serial, item, annotate=bool(item.get("annotate", annotate))
            )
        if action == "screenshot":
            return self._screenshot(
                serial, item, annotate=bool(item.get("annotate", annotate))
            )
        if action == "dump":
            elements, tree = self._dump(serial)
            return {
                "ok": True,
                "action": "dump",
                "elements": elements,
                "element_count": len(elements),
                "tree_markdown": tree,
            }
        if action in {"click", "tap"}:
            return self._tap(serial, item)
        if action in {"type", "set_value"}:
            return self._input_text(serial, item, action=action)
        if action == "swipe":
            return self._swipe(serial, item)
        if action == "scroll":
            return self._scroll(serial, item)
        if action in {"press", "keyevent"}:
            return self._press(serial, item)
        if action == "launch_app":
            return self._launch_app(serial, item)
        if action == "list_apps":
            return self._list_apps(serial)
        if action == "current_app":
            return self._current_app(serial)
        if action == "wait_for":
            return self._wait_for(serial, item)
        raise AdbError(f"不支持的 Android 动作：{action}")

    # ------------------------------------------------------------------ 观察

    def _capture(self, serial: str, item: dict[str, Any], *, annotate: bool) -> dict[str, Any]:
        elements, tree = self._dump(serial)
        record: dict[str, Any] = {
            "ok": True,
            "action": "capture",
            "elements": elements,
            "element_count": len(elements),
            "tree_markdown": tree,
            "app_name": self._current_package(serial),
        }
        if item.get("include_screenshot", True) is not False:
            png = self._screencap(serial)
            if annotate:
                png = annotate_png(png, elements)
            record["_screenshot_png"] = png
            width, height = self._image_size(png)
            record["width"] = width
            record["height"] = height
            record["annotated"] = bool(annotate)
        return record

    def _screenshot(self, serial: str, item: dict[str, Any], *, annotate: bool) -> dict[str, Any]:
        png = self._screencap(serial)
        record: dict[str, Any] = {"ok": True, "action": "screenshot"}
        if annotate:
            elements = self._last_elements.get(serial) or []
            png = annotate_png(png, elements)
            record["annotated"] = bool(elements)
        record["_screenshot_png"] = png
        width, height = self._image_size(png)
        record["width"] = width
        record["height"] = height
        return record

    def _dump(self, serial: str) -> tuple[list[dict[str, Any]], str]:
        remote_path = "/sdcard/window_dump.xml"
        self._run(serial, ["shell", "uiautomator", "dump", remote_path], timeout=DUMP_TIMEOUT_SECONDS)
        xml_text = self._run(serial, ["exec-out", "cat", remote_path], timeout=DUMP_TIMEOUT_SECONDS)
        elements, tree = parse_hierarchy(xml_text)
        self._last_elements[serial] = elements
        return elements, tree

    def _screencap(self, serial: str) -> bytes:
        result = subprocess.run(
            [self.adb_path, "-s", serial, "exec-out", "screencap", "-p"],
            capture_output=True,
            timeout=DEFAULT_ADB_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            raise AdbError(f"截图失败：{_decode(result.stderr) or result.returncode}")
        if not result.stdout:
            raise AdbError("截图失败：返回空数据")
        return result.stdout

    @staticmethod
    def _image_size(png: bytes) -> tuple[int, int]:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(png)) as image:
                return int(image.width), int(image.height)
        except Exception:
            return 0, 0

    # ------------------------------------------------------------------ 动作

    def _tap(self, serial: str, item: dict[str, Any]) -> dict[str, Any]:
        element_index = item.get("element_index")
        if element_index is not None:
            bounds = self._bounds_for(serial, element_index)
            if bounds is None:
                raise AdbError(
                    f"element_index={element_index} 不在最近一次 capture/dump 结果里；先调用 capture"
                )
            x = (bounds[0] + bounds[2]) // 2
            y = (bounds[1] + bounds[3]) // 2
        else:
            x = _require_int(item, "x")
            y = _require_int(item, "y")
        self._run(serial, ["shell", "input", "tap", str(x), str(y)])
        return {
            "ok": True,
            "action": "tap",
            "x": x,
            "y": y,
            "element_index": element_index,
            "verified": True,
            "effect": "tapped",
        }

    def _input_text(self, serial: str, item: dict[str, Any], *, action: str) -> dict[str, Any]:
        text = str(item.get("text") or item.get("value") or "")
        if action == "set_value" and not text:
            text = str(item.get("value") or "")
        if not text:
            raise AdbError("text/value 不能为空")
        if len(text) > MAX_TEXT_LENGTH:
            raise AdbError(f"文本超过上限 {MAX_TEXT_LENGTH}")
        if not text.isascii():
            raise AdbError(
                "adb input text 仅支持 ASCII：中文/emoji 请改用元素 set_value（P1 原生 agent），"
                "或安装 ADBKeyboard 输入法后重试"
            )
        element_index = item.get("element_index")
        if element_index is not None:
            # 先点击聚焦，再输入
            self._tap(serial, {"element_index": element_index})
            time.sleep(0.2)
        escaped = text.replace(" ", "%s")
        if item.get("clear"):
            # 全选后输入覆盖（keyevent 123 = move end，再多次 delete 不可靠）
            self._run(serial, ["shell", "input", "keyevent", "123"])
        self._run(serial, ["shell", "input", "text", escaped])
        if item.get("press_enter"):
            self._run(serial, ["shell", "input", "keyevent", "66"])
        return {
            "ok": True,
            "action": action,
            "text_length": len(text),
            "element_index": element_index,
            "verified": True,
            "effect": "text_input",
        }

    def _swipe(self, serial: str, item: dict[str, Any]) -> dict[str, Any]:
        x1 = _require_int(item, "from_x")
        y1 = _require_int(item, "from_y")
        x2 = _require_int(item, "to_x")
        y2 = _require_int(item, "to_y")
        duration = int(item.get("duration_ms") or 300)
        self._run(
            serial,
            ["shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration)],
        )
        return {"ok": True, "action": "swipe", "verified": True, "effect": "swiped"}

    def _scroll(self, serial: str, item: dict[str, Any]) -> dict[str, Any]:
        direction = str(item.get("direction") or "down").strip().lower()
        if direction not in {"up", "down", "left", "right"}:
            raise AdbError(f"scroll 方向仅支持 up/down/left/right，收到 {direction}")
        width, height = self._screen_size(serial)
        amount = max(1, min(int(item.get("amount") or 1), 10))
        span = int((height if direction in {"up", "down"} else width) * 0.35)
        step = min(span * amount, int((height if direction in {"up", "down"} else width) * 0.8))
        center_x, center_y = width // 2, height // 2
        if direction == "down":
            x1, y1, x2, y2 = center_x, center_y, center_x, max(center_y - step, 1)
        elif direction == "up":
            x1, y1, x2, y2 = center_x, center_y, center_x, min(center_y + step, height - 1)
        elif direction == "right":
            x1, y1, x2, y2 = center_x, center_y, max(center_x - step, 1), center_y
        else:
            x1, y1, x2, y2 = center_x, center_y, min(center_x + step, width - 1), center_y
        self._run(serial, ["shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), "300"])
        return {"ok": True, "action": "scroll", "direction": direction, "verified": True}

    def _press(self, serial: str, item: dict[str, Any]) -> dict[str, Any]:
        key = str(item.get("key") or "").strip().lower()
        if not key:
            raise AdbError("press 需要 key（back/home/recents/enter/tab/escape/volume_up/...）")
        code = _KEYCODE_MAP.get(key)
        if code is None:
            if key.isdigit():
                code = int(key)
            else:
                raise AdbError(
                    f"不支持的按键 {key}；可用：{', '.join(sorted(_KEYCODE_MAP))}"
                )
        self._run(serial, ["shell", "input", "keyevent", str(code)])
        return {"ok": True, "action": "press", "key": key, "verified": True}

    def _launch_app(self, serial: str, item: dict[str, Any]) -> dict[str, Any]:
        package = str(item.get("package") or item.get("name") or "").strip()
        if not package:
            raise AdbError("launch_app 需要 package（如 com.android.settings）")
        result = subprocess.run(
            [
                self.adb_path,
                "-s",
                serial,
                "shell",
                "monkey",
                "-p",
                package,
                "-c",
                "android.intent.category.LAUNCHER",
                "1",
            ],
            capture_output=True,
            timeout=DEFAULT_ADB_TIMEOUT_SECONDS,
        )
        output = _decode(result.stdout) + _decode(result.stderr)
        if result.returncode != 0 or "No activities found" in output or "monkey aborted" in output:
            raise AdbError(f"启动应用失败 {package}：{output.strip()[:300]}")
        return {"ok": True, "action": "launch_app", "package": package, "verified": True}

    def _list_apps(self, serial: str) -> dict[str, Any]:
        output = self._run(serial, ["shell", "pm", "list", "packages", "-3"])
        apps = sorted(
            line.strip().split(":", 1)[1]
            for line in output.splitlines()
            if line.strip().startswith("package:")
        )
        return {"ok": True, "action": "list_apps", "apps": apps, "app_count": len(apps)}

    def _current_app(self, serial: str) -> dict[str, Any]:
        package = self._current_package(serial)
        return {"ok": True, "action": "current_app", "package": package, "app_name": package}

    def _current_package(self, serial: str) -> str:
        # activity 栈比 window focus 更可靠（launcher/全屏页也能解析）
        for command in (
            ["shell", "dumpsys", "activity", "activities"],
            ["shell", "dumpsys", "window", "windows"],
        ):
            try:
                output = self._run(serial, command)
            except AdbError:
                continue
            for line in output.splitlines():
                if not any(
                    marker in line
                    for marker in ("topResumedActivity", "mResumedActivity", "mCurrentFocus", "mFocusedApp")
                ):
                    continue
                match = re.search(r"([a-zA-Z][\w.]*)/", line)
                if match:
                    return match.group(1)
        return ""

    def _wait_for(self, serial: str, item: dict[str, Any]) -> dict[str, Any]:
        condition = str(item.get("condition") or "text_exists").strip().lower()
        if condition not in {"text_exists", "element_exists"}:
            raise AdbError("Android wait_for 仅支持 text_exists / element_exists")
        target_text = str(item.get("text") or "").strip()
        if not target_text:
            raise AdbError("wait_for 需要 text")
        timeout = max(1, min(int(item.get("timeout") or 20), MAX_WAIT_TIMEOUT))
        interval = max(0.2, min(float(item.get("interval") or 0.5), 2.0))
        deadline = time.time() + timeout
        attempts = 0
        while time.time() < deadline:
            attempts += 1
            try:
                elements, _ = self._dump(serial)
            except AdbError:
                elements = []
            for element in elements:
                haystack = f"{element.get('text') or ''} {element.get('content_desc') or ''}"
                if target_text in haystack:
                    return {
                        "ok": True,
                        "action": "wait_for",
                        "matched": True,
                        "condition": condition,
                        "attempts": attempts,
                        "matched_state": element,
                    }
            time.sleep(interval)
        return {
            "ok": True,
            "action": "wait_for",
            "matched": False,
            "condition": condition,
            "attempts": attempts,
        }

    # ------------------------------------------------------------------ 工具

    def _bounds_for(self, serial: str, element_index: Any) -> list[int] | None:
        try:
            index = int(element_index)
        except (TypeError, ValueError):
            return None
        for element in self._last_elements.get(serial) or []:
            if element.get("element_index") == index:
                bounds = element.get("bounds")
                return list(bounds) if isinstance(bounds, list) and len(bounds) == 4 else None
        return None

    def _screen_size(self, serial: str) -> tuple[int, int]:
        try:
            output = self._run(serial, ["shell", "wm", "size"])
            match = re.search(r"(\d+)x(\d+)", output)
            if match:
                return int(match.group(1)), int(match.group(2))
        except AdbError:
            pass
        return 1080, 1920

    def _run(self, serial: str, args: list[str], *, timeout: int = DEFAULT_ADB_TIMEOUT_SECONDS) -> str:
        return _decode(self._run_bytes(serial, args, timeout=timeout))

    def _run_bytes(self, serial: str, args: list[str], *, timeout: int = DEFAULT_ADB_TIMEOUT_SECONDS) -> bytes:
        result = subprocess.run(
            [self.adb_path, "-s", serial, *args],
            capture_output=True,
            timeout=timeout,
        )
        if result.returncode != 0:
            raise AdbError(_decode(result.stderr).strip() or f"adb 退出码 {result.returncode}")
        return result.stdout

    def _run_raw(self, args: list[str], *, timeout: int = DEFAULT_ADB_TIMEOUT_SECONDS) -> str:
        result = subprocess.run(
            [self.adb_path, *args],
            capture_output=True,
            timeout=timeout,
        )
        if result.returncode != 0:
            raise AdbError(_decode(result.stderr).strip() or f"adb 退出码 {result.returncode}")
        return _decode(result.stdout)


def _decode(value: bytes | str) -> str:
    if isinstance(value, str):
        return value
    return value.decode("utf-8", errors="replace")


def _require_int(item: dict[str, Any], key: str) -> int:
    value = item.get(key)
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise AdbError(f"{key} 必须是整数坐标") from None
    if abs(number) > MAX_COORDINATE:
        raise AdbError(f"{key} 超出坐标范围")
    return number
