"""计算机控制 worker。

在用户授权的主机（桌面端/本地）执行受限的屏幕、鼠标、键盘操作，
用于让 Agent 真正“帮用户干活”：打开应用、点击按钮、输入内容、滚动页面。

双后端：
- **cua-driver 后端（默认优先）**：后台定向控制，不抢焦点、不移动真实鼠标，
  按 pid/window_id + element_index 走 UIA Invoke/PostMessage；需常驻 daemon。
- **pyautogui 后端（fallback）**：前台全局模拟（会抢焦点、动真实光标）。

后端选择：``COMPUTER_CONTROL_BACKEND`` = ``auto``（默认，cua 可用则用 cua）/
``cua`` / ``pyautogui``；每个动作亦可用 ``backend`` 字段显式覆盖。

安全模型：
- 仅接受 Authorization: Bearer <COMPUTER_CONTROL_TOKEN> 的请求。
- 默认只监听本机回环地址；不提供任意 shell 执行。
- 每个动作都经过白名单/参数范围校验，截图默认不返回内容（可显式请求）。
- cua-driver 依赖：需已安装并运行 daemon（桌面端主进程托管）。
- pyautogui 依赖可选：pip install pyautogui pillow（截图需要 Pillow）。
"""

from __future__ import annotations

import argparse
import base64
import hmac
import io
import json
import logging
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

try:
    from scripts import cua_driver_client
except ImportError:  # PyInstaller / 直接脚本运行场景
    import cua_driver_client  # type: ignore

try:
    from scripts import ui_fast_path
except ImportError:  # PyInstaller / 直接脚本运行场景
    import ui_fast_path  # type: ignore


logger = logging.getLogger("computer_control_worker")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8767
MAX_TEXT_LENGTH = 2000
MAX_COORDINATE = 100000
MAX_ACTIONS = 50
MAX_MULTI_TARGETS = 20

# 本机 UIA 快速路径进程级状态（只在 worker 内存中，不落盘、不外发）
_UI_CACHE = ui_fast_path.UiStateCache()
_UI_LOOP_GUARD = ui_fast_path.LoopGuard(max_repeat=2)
_UI_ROI_GATE = ui_fast_path.RoiGateStore()
_UI_FAST_ACTIONS = ui_fast_path.UI_FAST_ACTIONS
_UI_RETRYABLE_BEFORE_EXECUTE = frozenset({"stale_cache", "element_not_found", "ambiguous_target"})

# ---------------------------------------------------------------------------
# 电脑接管（2026-12-10）：前台降级许可 + 动作轨迹上报
#
# 设计口径（用户定调）：
# - cua 后台控制（不抢焦点/不动真实鼠标）是**默认方案**；
# - 只有它做不到的动作才**自动降级**到前台 GUI（pyautogui，真实鼠标键盘）；
# - 降级前查桌面端策略：`auto`=允许自动降级（覆盖层随动作出现、操作完自动消失）；
#   `off`=禁止（返回 needs_takeover，Agent 只能用后台方案或告知用户）；
#   查不到一律按禁止处理（fail-closed）。
#
# 轨迹上报：**只上报前台动作**（后台 cua 不移动真实鼠标，画假光标会误导），
# 桌面端据此创建覆盖层并续期空闲计时器——操作结束 4s 后自动消失。
# ---------------------------------------------------------------------------
ACTION_LABELS: dict[str, str] = {
    "click": "点击界面",
    "double_click": "双击界面",
    "right_click": "右键点击",
    "move": "移动鼠标",
    "drag": "拖拽",
    "scroll": "滚动页面",
    "type": "输入文字",
    "set_value": "填写内容",
    "press": "按键",
    "hotkey": "快捷键",
    "screenshot": "查看屏幕",
    "capture": "查看界面",
    "launch_app": "打开应用",
    "focus_window": "切换窗口",
    "resize_window": "调整窗口",
    "wait_for": "等待界面",
    "multi_select": "批量勾选",
    "multi_edit": "批量填写",
    "list_apps": "查看应用列表",
    "list_windows": "查看窗口列表",
}
_TAKEOVER_TIMEOUT_SECONDS = 1.5
_ACTIVITY_TIMEOUT_SECONDS = 1.5


def _bridge_url(env_key: str) -> str:
    return str(os.environ.get(env_key) or "").strip()


def _bridge_token() -> str:
    return str(os.environ.get("COMPUTER_BRIDGE_TOKEN") or "").strip()


def _post_bridge(url: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any] | None:
    """POST 到桌面端 bridge（带 Bearer）。失败返回 None，调用方自行降级。"""
    if not url:
        return None
    token = _bridge_token()
    try:
        import urllib.request

        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Authorization": f"Bearer {token}",
            },
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001 - bridge 不在线/超时一律按不可用处理
        return None


def computer_foreground_allowed() -> bool:
    """是否允许前台 GUI 降级（fail-closed：任何异常都视为不允许）。"""
    url = _bridge_url("COMPUTER_FOREGROUND_URL")
    if not url:
        return False
    # 查询是 GET 语义，但 bridge 只读 body 解析 JSON；发空对象即可
    result = _post_bridge(url, {}, timeout=_TAKEOVER_TIMEOUT_SECONDS)
    if not isinstance(result, dict):
        return False
    return bool(result.get("active"))


def _activity_label(item: dict[str, Any]) -> str:
    action = str(item.get("action") or "").strip().lower()
    label = ACTION_LABELS.get(action, action or "操作")
    if action == "hotkey":
        keys = item.get("keys") or []
        if keys:
            return f"按下 {'+'.join(str(k) for k in keys)}"
    if action == "press" and item.get("key"):
        return f"按下 {item.get('key')}"
    if action == "launch_app" and item.get("app"):
        return f"打开「{item.get('app')}」"
    if action in {"click", "double_click", "right_click"} and item.get("element_index") is not None:
        return f"{label}元素 #{item.get('element_index')}"
    return label


def report_computer_activity(
    actions: list[dict[str, Any]],
    results: list[dict[str, Any]],
    *,
    foreground: bool,
) -> None:
    """把动作轨迹上报给桌面端覆盖层（后台线程，失败静默）。

    只上报**带坐标**的动作会让光标跳动；带 element_index 的动作没有绝对坐标，
    只更新状态条文案（不伪造位置——光标乱飞比不显示更糟）。
    """
    url = _bridge_url("COMPUTER_BRIDGE_URL")
    if not url:
        return

    def _worker() -> None:
        for index, item in enumerate(actions, start=1):
            point_x = item.get("x")
            point_y = item.get("y")
            payload: dict[str, Any] = {
                "action": str(item.get("action") or ""),
                "label": _activity_label(item),
                "step": index,
                "foreground": bool(foreground),
                "ok": bool(index - 1 < len(results) and results[index - 1].get("ok", True)),
            }
            if isinstance(point_x, (int, float)) and isinstance(point_y, (int, float)):
                payload["x"] = int(point_x)
                payload["y"] = int(point_y)
            _post_bridge(url, payload, timeout=_ACTIVITY_TIMEOUT_SECONDS)

    try:
        import threading

        thread = threading.Thread(target=_worker, name="computer-activity", daemon=True)
        thread.start()
    except Exception:  # noqa: BLE001
        logger.debug("动作轨迹上报线程启动失败", exc_info=True)



# 前台全局模拟动作（pyautogui 后端也能执行）
_FOREGROUND_ACTIONS = frozenset(
    {"move", "click", "scroll", "type", "press", "hotkey", "screenshot", "multi_select", "multi_edit"}
)
# 仅 cua-driver 提供的能力（后台 / 应用管理 / 元素树 / 条件等待 / 窗口控制）
_CUA_ONLY_ACTIONS = frozenset(
    {
        "capture", "list_apps", "list_windows", "launch_app", "double_click", "right_click", "drag", "set_value",
        "wait_for", "focus_window", "resize_window",
    }
)
_ALLOWED_ACTIONS = _FOREGROUND_ACTIONS | _CUA_ONLY_ACTIONS | _UI_FAST_ACTIONS
_ALLOWED_KEYS = frozenset(
    {
        "enter", "tab", "esc", "escape", "space", "backspace", "delete",
        "ctrl", "control", "alt", "shift", "win", "cmd", "home", "end",
        "pageup", "pagedown", "insert",
        "up", "down", "left", "right",
        *(f"f{i}" for i in range(1, 25)),
        *(str(i) for i in range(10)),
        *(chr(code) for code in range(ord("a"), ord("z") + 1)),
    }
)


def _env(key: str, default: str = "") -> str:
    return str(os.environ.get(key, default) or "").strip()


def _resolve_backend(explicit: str = "") -> str:
    """解析生效后端：explicit > COMPUTER_CONTROL_BACKEND > auto。

    auto：cua-driver 可执行文件存在且 daemon 可达时用 cua，否则 pyautogui。
    """
    requested = (explicit or _env("COMPUTER_CONTROL_BACKEND", "auto")).strip().lower()
    if requested in {"cua", "pyautogui"}:
        return requested
    # auto
    if cua_driver_client.is_available():
        try:
            if cua_driver_client.daemon_reachable():
                return "cua"
        except Exception:  # noqa: BLE001 - 探测失败按不可用处理
            logger.warning("cua-driver daemon 探测失败，回退 pyautogui", exc_info=True)
    return "pyautogui"


# Android 动作白名单：详细参数校验由 gui_drivers.AdbDriver 负责（平台语义内聚）
_ANDROID_ALLOWED_ACTIONS = frozenset({
    "capture", "screenshot", "dump", "click", "tap", "type", "set_value",
    "swipe", "scroll", "press", "keyevent", "launch_app", "list_apps",
    "current_app", "wait_for",
})


def _ui_bool_field(raw: dict[str, Any], key: str, default: bool, prefix: str) -> tuple[bool, str]:
    value = raw.get(key)
    if value is None:
        return default, ""
    if isinstance(value, bool):
        return value, ""
    if isinstance(value, (int, float)):
        return bool(value), ""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "1", "yes"}:
            return True, ""
        if text in {"false", "0", "no"}:
            return False, ""
    return default, f"{prefix} 的 {key} 需为布尔值"


def _ui_selector_fields(raw: dict[str, Any], prefix: str) -> tuple[dict[str, Any], str]:
    item: dict[str, Any] = {}
    for key in ("hwnd", "pid"):
        value = raw.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, bool):
            return {}, f"{prefix} 的 {key} 需为整数"
        try:
            number = int(value)
        except (TypeError, ValueError):
            return {}, f"{prefix} 的 {key} 需为整数"
        if number <= 0:
            return {}, f"{prefix} 的 {key} 需为正整数"
        item[key] = number
    window_id = raw.get("window_id")
    if window_id not in (None, ""):
        if isinstance(window_id, bool):
            return {}, f"{prefix} 的 window_id 需为整数"
        try:
            window_handle = int(window_id)
        except (TypeError, ValueError):
            return {}, f"{prefix} 的 window_id 需为整数（ui_* 快速路径用窗口句柄）"
        if window_handle <= 0:
            return {}, f"{prefix} 的 window_id 需为正整数"
        item["window_id"] = window_handle
    title = raw.get("title")
    if title not in (None, ""):
        cleaned = ui_fast_path.clean_label(title, 200)
        if not cleaned:
            return {}, f"{prefix} 的 title 不能为空"
        item["title"] = cleaned
    return item, ""


def _validate_ui_fast_action(raw: dict[str, Any], action: str, index: int) -> tuple[dict[str, Any] | None, str]:
    prefix = f"actions[{index}]"
    item: dict[str, Any] = {"action": action}
    selector, error = _ui_selector_fields(raw, prefix)
    if error:
        return None, error
    item.update(selector)
    if action == "ui_observe":
        for key, default in (("include_stream", True), ("refresh", True)):
            value, error = _ui_bool_field(raw, key, default, prefix)
            if error:
                return None, error
            item[key] = value
        return item, ""
    if action in {"ui_click", "ui_set_value"}:
        normalized, error = ui_fast_path.normalize_ui_action(raw)
        if error or normalized is None:
            return None, f"{prefix} {error}"
        dry_run, error = _ui_bool_field(raw, "dry_run", False, prefix)
        if error:
            return None, error
        normalized["dry_run"] = dry_run
        item.update(normalized)
        item["action"] = action
        return item, ""
    if action == "ui_execute_plan":
        bools: dict[str, bool] = {}
        for key, default in (
            ("dry_run", False), ("stop_on_error", True), ("refresh_after", True), ("include_stream", True),
        ):
            value, error = _ui_bool_field(raw, key, default, prefix)
            if error:
                return None, error
            bools[key] = value
        raw_plan = raw.get("plan")
        raw_steps = raw.get("steps") if raw.get("steps") is not None else raw.get("actions")
        if raw_plan not in (None, ""):
            if isinstance(raw_plan, list):
                raw_list = raw_plan
            else:
                try:
                    raw_list = ui_fast_path.parse_ndjson_actions(str(raw_plan))
                except ValueError as exc:
                    return None, f"{prefix} 的 plan 解析失败: {exc}"
        elif isinstance(raw_steps, list):
            raw_list = raw_steps
        else:
            return None, f"{prefix} 的 ui_execute_plan 需要 plan（NDJSON 字符串）或 steps 列表"
        if not raw_list:
            return None, f"{prefix} 的 ui_execute_plan 至少需要一个步骤"
        if len(raw_list) > MAX_ACTIONS:
            return None, f"{prefix} 的 ui_execute_plan 步骤数超过上限 {MAX_ACTIONS}"
        steps: list[dict[str, Any]] = []
        for step_index, raw_step in enumerate(raw_list):
            step_prefix = f"{prefix}.steps[{step_index}]"
            if not isinstance(raw_step, dict):
                return None, f"{step_prefix} 必须是对象"
            normalized, error = ui_fast_path.normalize_ui_action(raw_step)
            if error or normalized is None:
                return None, f"{step_prefix} {error}"
            step_dry, error = _ui_bool_field(raw_step, "dry_run", False, step_prefix)
            if error:
                return None, error
            normalized["dry_run"] = step_dry
            steps.append(normalized)
        item.update(bools)
        item["steps"] = steps
        return item, ""
    if action == "ui_screenshot_change":
        raw_threshold = raw.get("threshold", 12)
        if isinstance(raw_threshold, bool):
            return None, f"{prefix} 的 threshold 需为整数"
        try:
            threshold = int(raw_threshold)
        except (TypeError, ValueError):
            return None, f"{prefix} 的 threshold 需为整数"
        if threshold < 0 or threshold > 255:
            return None, f"{prefix} 的 threshold 需在 0-255 之间"
        item["threshold"] = threshold
        return item, ""
    return None, f"{prefix} 不支持的 ui 快速路径动作: {action}"


def _validate_actions(actions: Any, *, target: str = "") -> tuple[list[dict[str, Any]], str]:
    """校验动作序列，返回 (规范化动作, 错误信息)。

    `target` 以 android 开头时只做基础校验（非空/数量/动作白名单），参数级校验交给
    `AdbDriver`——避免把手机语义硬塞进桌面校验分支，形成第二套规则。
    """
    if not isinstance(actions, list) or not actions:
        return [], "actions 不能为空"
    if len(actions) > MAX_ACTIONS:
        return [], f"actions 数量超过上限 {MAX_ACTIONS}"
    if _is_android_target(target):
        normalized_android: list[dict[str, Any]] = []
        for index, raw in enumerate(actions):
            if not isinstance(raw, dict):
                return [], f"actions[{index}] 必须是对象"
            action = str(raw.get("action") or "").strip().lower()
            if action not in _ANDROID_ALLOWED_ACTIONS:
                return [], f"actions[{index}] 不支持的 Android 动作: {action or '(空)'}"
            normalized_android.append({**raw, "action": action})
        return normalized_android, ""
    # ui_* 快速路径动作独立执行语义，禁止与 cua/pyautogui 动作混排
    ui_flags = [
        isinstance(raw, dict)
        and str(raw.get("action") or "").strip().lower() in _UI_FAST_ACTIONS
        for raw in actions
    ]
    if any(ui_flags) and not all(ui_flags):
        return [], "ui_* 快速路径动作不能与其它动作混排（每次请求只执行 ui_* 动作）"
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(actions):
        if not isinstance(raw, dict):
            return [], f"actions[{index}] 必须是对象"
        action = str(raw.get("action") or "").strip().lower()
        if action not in _ALLOWED_ACTIONS:
            return [], f"不支持的计算机操作: {action}"
        if action in _UI_FAST_ACTIONS:
            ui_item, ui_error = _validate_ui_fast_action(raw, action, index)
            if ui_error or ui_item is None:
                return [], ui_error
            normalized.append(ui_item)
            continue
        item: dict[str, Any] = {"action": action}
        # 通用可选字段：后端与 cua 定向参数（pid/window_id/element_token/delivery_mode）
        backend = str(raw.get("backend") or "").strip().lower()
        if backend:
            if backend not in {"cua", "pyautogui"}:
                return [], f"不支持的后端: {backend}"
            item["backend"] = backend
        for key in ("pid", "window_id", "element_index", "element_token", "delivery_mode", "app", "direction", "by"):
            value = raw.get(key)
            if value not in (None, ""):
                item[key] = value
        if action in {"move", "click", "double_click", "right_click"}:
            has_element = raw.get("element_index") is not None or raw.get("element_token")
            if has_element:
                # cua 元素寻址：不需要 x/y
                if action == "click":
                    item["button"] = str(raw.get("button") or "left").lower()
            else:
                try:
                    x = int(raw.get("x"))
                    y = int(raw.get("y"))
                except (TypeError, ValueError):
                    return [], f"{action} 需要整数 x/y"
                if abs(x) > MAX_COORDINATE or abs(y) > MAX_COORDINATE:
                    return [], f"{action} 坐标超出范围"
                item["x"] = x
                item["y"] = y
                if action == "click":
                    item["button"] = str(raw.get("button") or "left").lower()
                    item["clicks"] = max(int(raw.get("clicks") or 1), 1)
        elif action == "drag":
            if (
                raw.get("from_element") is not None
                or raw.get("from_element_token")
                or raw.get("to_element") is not None
                or raw.get("to_element_token")
            ):
                # 此前 from_element 被校验"接受"但实际被丢弃（静默无效）；改为显式拒绝，避免假支持
                return [], "drag 仅支持坐标（from_x/from_y/to_x/to_y）；元素拖拽暂不支持"
            for coord_key in ("from_x", "from_y", "to_x", "to_y"):
                if raw.get(coord_key) is None:
                    continue
                try:
                    item[coord_key] = int(raw[coord_key])
                except (TypeError, ValueError):
                    return [], f"drag 的 {coord_key} 需要整数"
            if not any(k in item for k in ("from_x", "to_x")):
                return [], "drag 需要 from/to 坐标"
        elif action == "set_value":
            if raw.get("value") is None:
                return [], "set_value 需要 value"
            item["value"] = raw.get("value")
        elif action == "launch_app":
            if not any(raw.get(k) for k in ("name", "path", "aumid", "bundle_id")):
                return [], "launch_app 需要 name/path/aumid/bundle_id"
            for key in ("name", "path", "aumid", "bundle_id"):
                if raw.get(key):
                    item[key] = raw[key]
        elif action == "scroll":
            try:
                item["amount"] = int(raw.get("amount") or 0)
            except (TypeError, ValueError):
                return [], "scroll 需要整数 amount"
        elif action == "type":
            text = str(raw.get("text") or "")
            if not text:
                return [], "type 需要 text"
            if len(text) > MAX_TEXT_LENGTH:
                return [], f"text 超过长度上限 {MAX_TEXT_LENGTH}"
            item["text"] = text
            # 对齐 Windows-MCP 的 Type 优点：clear=先清空再输入，press_enter=输入后回车提交
            item["clear"] = bool(raw.get("clear"))
            item["press_enter"] = bool(raw.get("press_enter"))
        elif action == "press":
            key = str(raw.get("key") or "").strip().lower()
            if key not in _ALLOWED_KEYS:
                return [], f"不支持的按键: {key}"
            item["key"] = key
        elif action == "hotkey":
            keys = raw.get("keys") or []
            if not isinstance(keys, list) or not keys:
                return [], "hotkey 需要 keys 列表"
            normalized_keys: list[str] = []
            for key in keys:
                normalized_key = str(key or "").strip().lower()
                if normalized_key not in _ALLOWED_KEYS:
                    return [], f"不支持的按键: {normalized_key}"
                normalized_keys.append(normalized_key)
            item["keys"] = normalized_keys
        elif action == "screenshot":
            item["return_base64"] = bool(raw.get("return_base64"))
        elif action == "capture":
            # cua：绑定窗口的元素树 + 截图（可选仅元素树 / 仅截图）
            item["include_screenshot"] = raw.get("include_screenshot", True)
            item["include_accessibility_tree"] = raw.get("include_accessibility_tree", True)
        elif action == "wait_for":
            condition = str(raw.get("condition") or "").strip().lower()
            if condition not in {"text_exists", "element_exists", "window_exists"}:
                return [], "wait_for 的 condition 必须为 text_exists/element_exists/window_exists"
            wait_text = str(raw.get("text") or "").strip()
            if not wait_text:
                return [], "wait_for 需要 text（等待出现的文本/元素名/窗口标题片段）"
            item["condition"] = condition
            item["text"] = wait_text[:200]
            try:
                item["timeout"] = max(1, min(int(raw.get("timeout") or 20), 60))
            except (TypeError, ValueError):
                return [], "wait_for 的 timeout 需要整数秒"
            try:
                item["interval"] = max(0.2, min(float(raw.get("interval") or 0.5), 2.0))
            except (TypeError, ValueError):
                return [], "wait_for 的 interval 需要数值秒"
            if condition in {"text_exists", "element_exists"} and item.get("pid") in (None, "") and item.get("window_id") in (None, ""):
                return [], "wait_for 的元素条件需要 pid 或 window_id（先用 capture/list_windows 定位窗口）"
        elif action in {"multi_select", "multi_edit"}:
            targets = raw.get("targets")
            if not isinstance(targets, list) or not targets:
                return [], f"{action} 需要 targets 列表"
            if len(targets) > MAX_MULTI_TARGETS:
                return [], f"{action} 的 targets 数量超过上限 {MAX_MULTI_TARGETS}"
            normalized_targets: list[dict[str, Any]] = []
            for target_index, target in enumerate(targets):
                if not isinstance(target, dict):
                    return [], f"{action} targets[{target_index}] 必须是对象"
                entry: dict[str, Any] = {}
                if target.get("element_index") is not None:
                    entry["element_index"] = target["element_index"]
                elif target.get("element_token"):
                    entry["element_token"] = str(target["element_token"])
                else:
                    try:
                        entry["x"] = int(target.get("x"))
                        entry["y"] = int(target.get("y"))
                    except (TypeError, ValueError):
                        return [], (
                            f"{action} targets[{target_index}] 需要 element_index/element_token 或整数 x/y"
                        )
                if action == "multi_edit":
                    target_text = str(target.get("text") or "")
                    if not target_text:
                        return [], f"multi_edit targets[{target_index}] 需要 text"
                    if len(target_text) > MAX_TEXT_LENGTH:
                        return [], f"multi_edit targets[{target_index}] 的 text 超过长度上限"
                    entry["text"] = target_text
                normalized_targets.append(entry)
            item["targets"] = normalized_targets
            if action == "multi_select":
                item["press_ctrl"] = bool(raw.get("press_ctrl"))
            else:
                item["clear"] = bool(raw.get("clear"))
        elif action == "focus_window":
            if item.get("pid") in (None, ""):
                return [], "focus_window 需要 pid"
        elif action == "resize_window":
            if item.get("pid") in (None, "") or item.get("window_id") in (None, ""):
                return [], "resize_window 需要 pid 与 window_id（先用 list_windows 获取）"
            frame_fields: dict[str, int] = {}
            for frame_key in ("x", "y", "width", "height"):
                if raw.get(frame_key) is None:
                    continue
                try:
                    frame_fields[frame_key] = int(raw[frame_key])
                except (TypeError, ValueError):
                    return [], f"resize_window 的 {frame_key} 需要整数"
            if not frame_fields:
                return [], "resize_window 需要至少一个目标字段（x/y/width/height）"
            item["frame"] = frame_fields
        normalized.append(item)
    return normalized, ""


def _cua_args(item: dict[str, Any], *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """从规范化动作中提取 cua-driver 目标参数（pid/window_id/element*）。"""
    args: dict[str, Any] = {}
    for key in ("pid", "window_id", "element_index", "element_token", "delivery_mode", "app", "direction", "by"):
        if item.get(key) not in (None, ""):
            args[key] = item[key]
    if extra:
        args.update(extra)
    return args


def _wait_for_cua(item: dict[str, Any]) -> dict[str, Any]:
    """等待界面条件（cua 后端）：worker 内轮询，命中即返回。

    - text_exists / element_exists：get_window_state(query=…) 投影，返回元素非空即命中
    - window_exists：list_windows 按窗口标题子串匹配
    轮询总时长受 timeout 约束（≤60s），单次 cua 调用自带 60s 上限。
    """
    import time as _time

    condition = item["condition"]
    needle = item["text"].lower()
    timeout = float(item.get("timeout") or 20)
    interval = float(item.get("interval") or 0.5)
    deadline = _time.monotonic() + timeout
    attempts = 0
    last_error = ""
    while True:
        attempts += 1
        matched_state: dict[str, Any] = {}
        satisfied = False
        if condition == "window_exists":
            outcome = cua_driver_client.call_tool("list_windows", {})
            if outcome.get("ok"):
                for window in (outcome.get("result") or {}).get("windows") or []:
                    title = str(window.get("title") or window.get("name") or "")
                    if needle in title.lower():
                        satisfied = True
                        matched_state = {
                            "window_title": title,
                            "window_id": window.get("window_id"),
                            "pid": window.get("pid"),
                        }
                        break
            else:
                last_error = outcome.get("error") or "list_windows 失败"
        else:
            outcome = cua_driver_client.call_tool(
                "get_window_state",
                _cua_args(item, extra={"include_screenshot": False, "query": item["text"]}),
            )
            if outcome.get("ok"):
                payload = outcome.get("result") or {}
                elements = payload.get("elements") or []
                returned = payload.get("returned_element_count")
                count = int(returned) if isinstance(returned, int) else len(elements)
                if count > 0:
                    satisfied = True
                    first = elements[0] if elements else {}
                    matched_state = {
                        "element_index": first.get("element_index"),
                        "label": first.get("label"),
                        "role": first.get("role"),
                    }
            else:
                last_error = outcome.get("error") or "get_window_state 失败"
        if satisfied:
            return {
                "ok": True,
                "result": {
                    "matched": True,
                    "condition": condition,
                    "attempts": attempts,
                    "matched_state": matched_state,
                },
            }
        if _time.monotonic() >= deadline:
            result: dict[str, Any] = {"matched": False, "condition": condition, "attempts": attempts}
            if last_error:
                result["last_error"] = last_error
            return {
                "ok": False,
                "error": f"等待超时（{timeout:g}s）：{condition} 未满足",
                "result": result,
            }
        _time.sleep(min(interval, max(0.0, deadline - _time.monotonic())))


def _cua_target_args(item: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """批量动作的单项 cua 目标参数：元素寻址优先，否则坐标。"""
    extra: dict[str, Any] = {}
    if target.get("element_index") is not None:
        extra["element_index"] = target["element_index"]
    elif target.get("element_token"):
        extra["element_token"] = target["element_token"]
    else:
        extra["x"] = target["x"]
        extra["y"] = target["y"]
    return _cua_args(item, extra=extra)


def _multi_select_cua(item: dict[str, Any]) -> dict[str, Any]:
    """批量选择：逐项点击并返回逐项回执（单项失败不中断）。"""
    if item.get("press_ctrl"):
        return {
            "ok": False,
            "error": (
                "cua 后端暂不支持 press_ctrl（Ctrl 组合多选：其 press_key 无按住语义）；"
                "复选框/按钮等逐项选择请用 press_ctrl=false"
            ),
        }
    items: list[dict[str, Any]] = []
    for index, target in enumerate(item["targets"]):
        outcome = cua_driver_client.call_tool("click", _cua_target_args(item, target))
        record: dict[str, Any] = {"index": index, "ok": bool(outcome.get("ok"))}
        if not outcome.get("ok"):
            record["error"] = outcome.get("error") or "click 失败"
        items.append(record)
    success_count = sum(1 for record in items if record["ok"])
    return {
        "ok": success_count > 0,
        "result": {
            "items": items,
            "selected_count": success_count,
            "requested_count": len(items),
            "partial": success_count != len(items),
        },
        **({"error": "全部目标选择失败"} if success_count == 0 else {}),
    }


def _multi_edit_cua(item: dict[str, Any]) -> dict[str, Any]:
    """批量填写：逐项定位并输入文本，返回逐项回执（单项失败不中断）。"""
    items: list[dict[str, Any]] = []
    for index, target in enumerate(item["targets"]):
        args = _cua_target_args(item, target)
        if item.get("clear"):
            cua_driver_client.call_tool("hotkey", _cua_args(item, extra={"keys": ["ctrl", "a"]}))
        outcome = cua_driver_client.call_tool("type_text", {**args, "text": target["text"]})
        record: dict[str, Any] = {"index": index, "ok": bool(outcome.get("ok"))}
        if not outcome.get("ok"):
            record["error"] = outcome.get("error") or "type_text 失败"
        items.append(record)
    success_count = sum(1 for record in items if record["ok"])
    return {
        "ok": success_count > 0,
        "result": {
            "items": items,
            "filled_count": success_count,
            "requested_count": len(items),
            "partial": success_count != len(items),
        },
        **({"error": "全部目标填写失败"} if success_count == 0 else {}),
    }


def _resize_window_cua(item: dict[str, Any]) -> dict[str, Any]:
    """调整窗口位置/尺寸：先取当前 frame 合并缺省字段，再交给 set_window_frame（带几何读回验证）。"""
    pid = item["pid"]
    window_id = item["window_id"]
    frame = dict(item.get("frame") or {})
    missing = [key for key in ("x", "y", "width", "height") if key not in frame]
    if missing:
        outcome = cua_driver_client.call_tool("list_windows", {"pid": pid})
        if not outcome.get("ok"):
            return {"ok": False, "error": outcome.get("error") or "list_windows 失败（无法获取当前窗口位置）"}
        current: dict[str, Any] = {}
        for window in (outcome.get("result") or {}).get("windows") or []:
            if int(window.get("window_id") or 0) == int(window_id):
                current = window.get("frame") or window.get("bounds") or {}
                break
        for key in missing:
            if key not in current:
                return {
                    "ok": False,
                    "error": f"无法确定窗口的 {key}（list_windows 未返回），请在动作参数中显式提供",
                }
            frame[key] = current[key]
    return cua_driver_client.call_tool(
        "set_window_frame",
        {"pid": pid, "window_id": window_id, **frame},
    )


def _run_cua_action(item: dict[str, Any]) -> dict[str, Any]:
    """执行单个动作（cua-driver 后端）。返回结果片段或错误。"""
    action = item["action"]
    if action == "capture":
        return cua_driver_client.call_tool(
            "get_window_state",
            _cua_args(
                item,
                extra={
                    "include_screenshot": item.get("include_screenshot", True),
                    "include_accessibility_tree": item.get("include_accessibility_tree", True),
                },
            ),
        )
    if action == "list_apps":
        return cua_driver_client.call_tool("list_apps", {})
    if action == "list_windows":
        return cua_driver_client.call_tool("list_windows", _cua_args(item))
    if action == "launch_app":
        extra: dict[str, Any] = {}
        for key in ("name", "path", "aumid", "bundle_id"):
            if item.get(key):
                extra[key] = item[key]
        return cua_driver_client.call_tool("launch_app", extra)
    if action in {"click", "double_click", "right_click"}:
        tool = {"click": "click", "double_click": "double_click", "right_click": "right_click"}[action]
        extra = {}
        if action == "click":
            if item.get("button"):
                extra["button"] = item["button"]
            if item.get("clicks"):
                extra["count"] = item["clicks"]
        if "element_index" not in item and "element_token" not in item:
            extra["x"] = item["x"]
            extra["y"] = item["y"]
        return cua_driver_client.call_tool(tool, _cua_args(item, extra=extra))
    if action == "move":
        args = _cua_args(item, extra={"x": item["x"], "y": item["y"]})
        return cua_driver_client.call_tool("move_cursor", args)
    if action == "drag":
        extra = {}
        for key in ("from_x", "from_y", "to_x", "to_y"):
            if item.get(key) is not None:
                extra[key] = item[key]
        return cua_driver_client.call_tool("drag", _cua_args(item, extra=extra))
    if action == "scroll":
        direction = str(item.get("direction") or "down").lower()
        extra = {"amount": item.get("amount") or 3}
        if item.get("by"):
            extra["by"] = item["by"]
        return cua_driver_client.call_tool(f"scroll_{direction}", _cua_args(item, extra=extra))
    if action == "type":
        if item.get("clear"):
            # cua 无"清空输入框"原语：定向 Ctrl+A 全选后由 type_text 覆盖
            cua_driver_client.call_tool("hotkey", _cua_args(item, extra={"keys": ["ctrl", "a"]}))
        outcome = cua_driver_client.call_tool("type_text", _cua_args(item, extra={"text": item["text"]}))
        if item.get("press_enter") and outcome.get("ok"):
            cua_driver_client.call_tool("press_key", _cua_args(item, extra={"key": "enter"}))
        return outcome
    if action == "press":
        return cua_driver_client.call_tool("press_key", _cua_args(item, extra={"key": item["key"]}))
    if action == "hotkey":
        return cua_driver_client.call_tool("hotkey", _cua_args(item, extra={"keys": item["keys"]}))
    if action == "set_value":
        return cua_driver_client.call_tool("set_value", _cua_args(item, extra={"value": item["value"]}))
    if action == "screenshot":
        return cua_driver_client.call_tool("get_desktop_state", {})
    if action == "wait_for":
        return _wait_for_cua(item)
    if action == "multi_select":
        return _multi_select_cua(item)
    if action == "multi_edit":
        return _multi_edit_cua(item)
    if action == "focus_window":
        return cua_driver_client.call_tool("bring_to_front", _cua_args(item))
    if action == "resize_window":
        return _resize_window_cua(item)
    return {"ok": False, "error": f"cua 后端不支持的动作: {action}"}


def _run_actions_cua(actions: list[dict[str, Any]]) -> dict[str, Any]:
    """cua-driver 后端：后台定向控制，不抢焦点、不移动真实鼠标。"""
    results: list[dict[str, Any]] = []
    screenshot_base64 = ""
    for item in actions:
        outcome = _run_cua_action(item)
        if not outcome.get("ok"):
            # background 不可用等结构化拒绝：原样上报，交由上层决定是否升前台
            return {
                "ok": False,
                "error": outcome.get("error") or "cua-driver 动作失败",
                "backend": "cua",
                "results": results + [{"action": item["action"], "ok": False, "detail": outcome}],
            }
        payload = outcome.get("result") or {}
        record: dict[str, Any] = {"action": item["action"], "ok": True, "backend": "cua"}
        if item["action"] == "screenshot":
            b64 = payload.get("screenshot_png_b64") or ""
            if item.get("return_base64"):
                screenshot_base64 = b64
            record["width"] = payload.get("screenshot_width") or payload.get("screen_width")
            record["height"] = payload.get("screenshot_height") or payload.get("screen_height")
        else:
            # 保留 cua 的结构化回执（effect/escalation/delivery 等），供 Agent 判断
            for key in (
                "effect", "escalation", "delivery", "route", "verified", "code",
                "elements", "element_count", "tree_markdown", "app_name", "window_title",
                "pid", "window_id", "running", "active", "name", "bundle_id",
                "windows", "apps", "processes",
                "width", "height", "screen_width", "screen_height",
                # P2 新动作回执：等待条件 / 批量结果 / 窗口控制
                "matched", "condition", "attempts", "matched_state",
                "items", "selected_count", "filled_count", "requested_count", "partial",
                "previous_fg_hwnd", "now_fg_hwnd",
                "frame", "geometry", "verified_geometry",
            ):
                if key in payload:
                    record[key] = payload[key]
            # capture 的截图（仅在显式要求时透传 base64）
            if item["action"] == "capture" and item.get("include_screenshot"):
                b64 = payload.get("screenshot_png_b64")
                if b64 and item.get("return_base64"):
                    screenshot_base64 = b64
        results.append(record)
    return {"ok": True, "backend": "cua", "results": results, "screenshot_base64": screenshot_base64}


def _run_actions_pyautogui(actions: list[dict[str, Any]]) -> dict[str, Any]:
    """pyautogui 后端：前台全局模拟（会抢焦点、移动真实光标）。"""
    try:
        import pyautogui
    except ImportError:
        return {
            "ok": False,
            "error": "计算机控制 worker 未安装 pyautogui，且 cua-driver 后端不可用；"
                     "请安装 cua-driver 或 pip install pyautogui pillow",
        }
    except SystemExit as exc:
        return {
            "ok": False,
            "error": f"计算机控制 worker 初始化失败（可能缺少 tkinter/X 依赖）: {exc}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": f"计算机控制 worker 初始化失败: {exc}",
        }
    pyautogui.FAILSAFE = True
    results: list[dict[str, Any]] = []
    screenshot_base64 = ""
    try:
        for item in actions:
            action = item["action"]
            if action == "move":
                pyautogui.moveTo(item["x"], item["y"], duration=0.15)
                results.append({"action": action, "ok": True, "backend": "pyautogui"})
            elif action == "click":
                pyautogui.click(item["x"], item["y"], button=item["button"], clicks=item["clicks"])
                results.append({"action": action, "ok": True, "backend": "pyautogui"})
            elif action == "scroll":
                pyautogui.scroll(item["amount"])
                results.append({"action": action, "ok": True, "backend": "pyautogui"})
            elif action == "type":
                if item.get("clear"):
                    pyautogui.hotkey("ctrl", "a")
                    pyautogui.press("delete")
                pyautogui.typewrite(item["text"], interval=0.01)
                if item.get("press_enter"):
                    pyautogui.press("enter")
                results.append({"action": action, "ok": True, "backend": "pyautogui"})
            elif action == "multi_select":
                targets = item["targets"]
                for target in targets:
                    if "x" not in target:
                        return {
                            "ok": False,
                            "error": "pyautogui 后端仅支持坐标 targets（元素寻址需 cua-driver 后端）",
                            "backend": "pyautogui",
                            "results": results,
                        }
                if item.get("press_ctrl"):
                    pyautogui.keyDown("ctrl")
                try:
                    for target in targets:
                        pyautogui.click(target["x"], target["y"])
                finally:
                    if item.get("press_ctrl"):
                        pyautogui.keyUp("ctrl")
                results.append({
                    "action": action, "ok": True, "backend": "pyautogui",
                    "selected_count": len(targets), "requested_count": len(targets), "partial": False,
                })
            elif action == "multi_edit":
                targets = item["targets"]
                for target in targets:
                    if "x" not in target:
                        return {
                            "ok": False,
                            "error": "pyautogui 后端仅支持坐标 targets（元素寻址需 cua-driver 后端）",
                            "backend": "pyautogui",
                            "results": results,
                        }
                for target in targets:
                    pyautogui.click(target["x"], target["y"])
                    if item.get("clear"):
                        pyautogui.hotkey("ctrl", "a")
                        pyautogui.press("delete")
                    pyautogui.typewrite(target["text"], interval=0.01)
                results.append({
                    "action": action, "ok": True, "backend": "pyautogui",
                    "filled_count": len(targets), "requested_count": len(targets), "partial": False,
                })
            elif action == "press":
                pyautogui.press(item["key"])
                results.append({"action": action, "ok": True, "backend": "pyautogui"})
            elif action == "hotkey":
                pyautogui.hotkey(*item["keys"])
                results.append({"action": action, "ok": True, "backend": "pyautogui"})
            elif action == "screenshot":
                image = pyautogui.screenshot()
                if item.get("return_base64"):
                    buffer = io.BytesIO()
                    image.save(buffer, format="PNG")
                    screenshot_base64 = base64.b64encode(buffer.getvalue()).decode("ascii")
                results.append({
                    "action": action, "ok": True, "backend": "pyautogui",
                    "width": image.width, "height": image.height,
                })
            else:
                return {
                    "ok": False,
                    "error": f"pyautogui 后端不支持的动作: {action}（需 cua-driver 后端）",
                    "backend": "pyautogui",
                    "results": results,
                }
    except Exception as exc:
        logger.warning("计算机动作执行失败", exc_info=True)
        return {"ok": False, "error": f"计算机动作执行失败: {exc}", "backend": "pyautogui", "results": results}
    return {"ok": True, "backend": "pyautogui", "results": results, "screenshot_base64": screenshot_base64}


def _reset_ui_fast_state() -> None:
    """清空本机 UIA 缓存 / 循环熔断 / 变化门控基线（测试与排障用）。"""
    _UI_CACHE.clear()
    _UI_LOOP_GUARD.reset()
    _UI_ROI_GATE.clear()


def _ui_error(code: str, error: str, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "code": code,
        "error": error,
        "action_source": "uia_fast",
        "backend": "uia_fast",
    }
    out.update(extra)
    return out


def _ui_resolve_hwnd(item: dict[str, Any]) -> tuple[int | None, str]:
    return ui_fast_path.resolve_window_hwnd(
        hwnd=item.get("hwnd"),
        pid=item.get("pid"),
        window_id=item.get("window_id"),
        title=item.get("title"),
    )


def _ui_layer_for(hwnd: int, *, force_observe: bool = False) -> tuple[dict[str, Any] | None, bool, str]:
    key = str(hwnd)
    if not force_observe:
        cached = _UI_CACHE.current(key)
        if cached is not None:
            return cached, True, ""
    layer, error = ui_fast_path.observe_window(hwnd=hwnd)
    if layer is None:
        return None, False, error
    stored = _UI_CACHE.put(str(layer.get("key") or key), layer)
    return stored, False, ""


def _ui_layer_response(layer: dict[str, Any], *, include_stream: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "hwnd": layer.get("hwnd"),
        "title": layer.get("title") or "",
        "window_rect": layer.get("window_rect"),
        "strict_fingerprint": layer.get("fingerprint") or "",
        "structural_fingerprint": layer.get("structural_fingerprint") or "",
        "stats": layer.get("stats") or {},
        "version": layer.get("version"),
        "truncated": bool(layer.get("truncated")),
        "capture_ms": layer.get("capture_ms"),
        "serialize_ms": layer.get("serialize_ms"),
    }
    if include_stream:
        out["stream_text"] = layer.get("stream_text") or ""
    return out


def _ui_step_payload(source: dict[str, Any], *, force_action: str = "") -> dict[str, Any]:
    raw_action = force_action or str(source.get("action") or "")
    if raw_action in {"ui_click", "click"}:
        action = "click"
    elif raw_action in {"ui_set_value", "set_value"}:
        action = "set_value"
    else:
        action = raw_action
    payload: dict[str, Any] = {
        "action": action,
        "name": str(source.get("name") or ""),
        "dry_run": bool(source.get("dry_run")),
    }
    role = str(source.get("role") or "")
    if role:
        payload["role"] = role
    if action == "set_value":
        payload["text"] = str(source.get("text") or "")
    return payload


def _ui_action_signature(hwnd: int, payload: dict[str, Any]) -> str:
    base = {
        "hwnd": int(hwnd),
        "action": payload.get("action"),
        "name": ui_fast_path.name_key(payload.get("name")),
        "role": payload.get("role") or "",
    }
    if payload.get("action") == "set_value":
        base["text"] = str(payload.get("text") or "")
    return json.dumps(base, ensure_ascii=False, sort_keys=True)


def _ui_execute_with_reobserve(
    hwnd: int,
    payload: dict[str, Any],
    layer: dict[str, Any],
    *,
    dry_run: bool,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """执行动作；仅在尚未执行即失败的缓存过期类错误时重观测并重试一次。"""
    result = ui_fast_path.execute_ui_action(hwnd, payload, layer, dry_run=dry_run)
    if dry_run or result.get("ok") or result.get("code") not in _UI_RETRYABLE_BEFORE_EXECUTE:
        return result, layer, False
    fresh, error = ui_fast_path.observe_window(hwnd=hwnd)
    if fresh is None:
        enriched = dict(result)
        enriched["reobserve_error"] = error
        return enriched, layer, False
    stored = _UI_CACHE.put(str(fresh.get("key") or hwnd), fresh)
    retry = ui_fast_path.execute_ui_action(hwnd, payload, stored, dry_run=False)
    retry["reobserved"] = True
    return retry, stored, True


def _ui_observe_item(item: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    hwnd, error = _ui_resolve_hwnd(item)
    if hwnd is None:
        return _ui_error("window_not_found", error, action="ui_observe")
    include_stream = bool(item.get("include_stream", True))
    if not bool(item.get("refresh", True)):
        cached = _UI_CACHE.current(str(hwnd))
        if cached is not None:
            out = _ui_layer_response(cached, include_stream=include_stream)
            out.update({
                "action": "ui_observe",
                "action_source": "uia_fast",
                "backend": "uia_fast",
                "hwnd": hwnd,
                "cache_hit": True,
                "cache": _UI_CACHE.stats(),
                "total_ms": round((time.perf_counter() - started) * 1000.0, 1),
            })
            return out
    layer, error = ui_fast_path.observe_window(hwnd=hwnd)
    if layer is None:
        return _ui_error("uia_failed", error, action="ui_observe", hwnd=hwnd)
    stored = _UI_CACHE.put(str(layer.get("key") or hwnd), layer)
    out = _ui_layer_response(stored, include_stream=include_stream)
    out.update({
        "action": "ui_observe",
        "action_source": "uia_fast",
        "backend": "uia_fast",
        "hwnd": hwnd,
        "cache_hit": False,
        "cache": _UI_CACHE.stats(),
        "total_ms": round((time.perf_counter() - started) * 1000.0, 1),
    })
    return out


def _ui_mutate_item(item: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    hwnd, error = _ui_resolve_hwnd(item)
    if hwnd is None:
        return _ui_error("window_not_found", error, action=item["action"], name=item.get("name"))
    dry_run = bool(item.get("dry_run"))
    payload = _ui_step_payload(item)
    if not dry_run and not _UI_LOOP_GUARD.allow(_ui_action_signature(hwnd, payload)):
        return _ui_error(
            "loop_detected",
            "连续重复相同 ui 操作超过上限（疑似循环），已熔断；请先 ui_observe 确认界面状态",
            action=item["action"],
            name=item.get("name"),
        )
    layer, cache_hit, error = _ui_layer_for(hwnd)
    if layer is None:
        return _ui_error("uia_failed", error, action=item["action"], hwnd=hwnd)
    result, used_layer, reobserved = _ui_execute_with_reobserve(hwnd, payload, layer, dry_run=dry_run)
    record = dict(result)
    record.update({
        "action": item["action"],
        "ui_action": payload["action"],
        "action_source": "uia_fast",
        "backend": "uia_fast",
        "hwnd": hwnd,
        "layer_version": used_layer.get("version"),
        "cache_hit": cache_hit,
        "reobserved": bool(reobserved or result.get("reobserved")),
        "total_ms": round((time.perf_counter() - started) * 1000.0, 1),
    })
    return record


def _ui_plan_finish(
    hwnd: int,
    item: dict[str, Any],
    results: list[dict[str, Any]],
    *,
    ok: bool,
    error: str = "",
    code: str = "",
    started: float | None = None,
    executed_real: bool = False,
    cache_hit: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": ok,
        "action": "ui_execute_plan",
        "action_source": "uia_fast",
        "backend": "uia_fast",
        "dry_run": bool(item.get("dry_run")),
        "hwnd": hwnd,
        "cache_hit": bool(cache_hit),
        "steps_total": len(item.get("steps") or []),
        "steps_ok": sum(1 for r in results if r.get("ok")),
        "results": results,
    }
    if error:
        out["error"] = error
    if code:
        out["code"] = code
    if executed_real and bool(item.get("refresh_after", True)):
        fresh, observe_error = ui_fast_path.observe_window(hwnd=hwnd)
        if fresh is None:
            out["post_observe_error"] = observe_error
        else:
            stored = _UI_CACHE.put(str(fresh.get("key") or hwnd), fresh)
            post = _ui_layer_response(stored, include_stream=bool(item.get("include_stream", True)))
            post["cache_hit"] = False
            out["post_observe"] = post
    out["cache"] = _UI_CACHE.stats()
    if started is not None:
        out["total_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    return out


def _ui_execute_plan_item(item: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    hwnd, error = _ui_resolve_hwnd(item)
    if hwnd is None:
        return _ui_error("window_not_found", error, action="ui_execute_plan")
    layer, cache_hit, error = _ui_layer_for(hwnd)
    if layer is None:
        return _ui_error("uia_failed", error, action="ui_execute_plan", hwnd=hwnd)
    plan_dry = bool(item.get("dry_run"))
    stop_on_error = bool(item.get("stop_on_error", True))
    results: list[dict[str, Any]] = []
    executed_real = False
    for step_index, step in enumerate(item.get("steps") or []):
        step_dry = plan_dry or bool(step.get("dry_run"))
        payload = _ui_step_payload(step, force_action=str(step.get("action") or ""))
        action_name = "ui_click" if payload["action"] == "click" else "ui_set_value"
        if not step_dry and not _UI_LOOP_GUARD.allow(_ui_action_signature(hwnd, payload)):
            record = {
                "step": step_index,
                "ok": False,
                "action": action_name,
                "ui_action": payload["action"],
                "name": payload.get("name"),
                "code": "loop_detected",
                "error": "连续重复相同 ui 操作超过上限（疑似循环），已熔断",
                "action_source": "uia_fast",
                "backend": "uia_fast",
            }
            results.append(record)
            return _ui_plan_finish(
                hwnd, item, results,
                ok=False, error=record["error"], code="loop_detected",
                started=started, executed_real=executed_real, cache_hit=cache_hit,
            )
        result, layer, reobserved = _ui_execute_with_reobserve(hwnd, payload, layer, dry_run=step_dry)
        record = dict(result)
        record.update({
            "step": step_index,
            "action": action_name,
            "ui_action": payload["action"],
            "action_source": "uia_fast",
            "backend": "uia_fast",
            "name": payload.get("name"),
            "reobserved": bool(reobserved or result.get("reobserved")),
        })
        results.append(record)
        if step_dry:
            continue
        if record.get("ok"):
            executed_real = True
            continue
        if stop_on_error:
            return _ui_plan_finish(
                hwnd, item, results,
                ok=False,
                error=str(record.get("error") or "ui_execute_plan 步骤执行失败"),
                code=str(record.get("code") or "execute_failed"),
                started=started,
                executed_real=executed_real,
                cache_hit=cache_hit,
            )
    ok = bool(results) and all(r.get("ok") for r in results)
    if not ok:
        failed = next((r for r in results if not r.get("ok")), {})
        return _ui_plan_finish(
            hwnd, item, results,
            ok=False,
            error=str(failed.get("error") or "ui_execute_plan 部分步骤失败"),
            code=str(failed.get("code") or "execute_failed"),
            started=started,
            executed_real=executed_real,
            cache_hit=cache_hit,
        )
    return _ui_plan_finish(
        hwnd, item, results, ok=True, started=started, executed_real=executed_real, cache_hit=cache_hit,
    )


def _ui_screenshot_change_item(item: dict[str, Any]) -> dict[str, Any]:
    hwnd, error = _ui_resolve_hwnd(item)
    if hwnd is None:
        return _ui_error("window_not_found", error, action="ui_screenshot_change")
    result = ui_fast_path.screenshot_change(hwnd, _UI_ROI_GATE, threshold=int(item.get("threshold", 12)))
    out = dict(result)
    out.update({
        "action": "ui_screenshot_change",
        "action_source": "uia_fast",
        "backend": "uia_fast",
        "hwnd": hwnd,
    })
    if not out.get("ok") and not out.get("error"):
        out["error"] = "截屏变化门控失败"
    return out


def _run_ui_fast_actions(actions: list[dict[str, Any]]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for item in actions:
        action = item["action"]
        if action == "ui_observe":
            result = _ui_observe_item(item)
        elif action in {"ui_click", "ui_set_value"}:
            result = _ui_mutate_item(item)
        elif action == "ui_execute_plan":
            result = _ui_execute_plan_item(item)
        elif action == "ui_screenshot_change":
            result = _ui_screenshot_change_item(item)
        else:
            result = _ui_error("unsupported_ui_action", f"不支持的 ui 快速路径动作: {action}", action=action)
        results.append(result)
        if not result.get("ok"):
            return {
                "ok": False,
                "error": result.get("error") or "ui 快速路径动作失败",
                "code": result.get("code") or "ui_action_failed",
                "action_source": "uia_fast",
                "backend": "uia_fast",
                "results": results,
                "screenshot_base64": "",
            }
    return {
        "ok": True,
        "action_source": "uia_fast",
        "backend": "uia_fast",
        "results": results,
        "screenshot_base64": "",
    }


def _is_android_target(target: str) -> bool:
    return str(target or "").strip().lower().startswith("android")


def _run_actions(
    actions: list[dict[str, Any]],
    *,
    target: str = "",
    annotate: bool = False,
) -> dict[str, Any]:
    """执行已校验的动作序列（按 target / backend 路由）。

    `target="android"` / `"android:<serial>"` 走 Android 驱动（ADB，开发/测试通道；
    P1 的原生无障碍 agent 复用同一驱动协议与动作词汇）；其余走桌面 cua/pyautogui。
    """
    ui_items = [item for item in actions if item.get("action") in _UI_FAST_ACTIONS]
    if ui_items:
        if len(ui_items) != len(actions):
            return {"ok": False, "error": "ui_* 快速路径动作不能与其它动作混排（每次请求只执行 ui_* 动作）"}
        if _is_android_target(target):
            return {"ok": False, "error": "Android 目标不支持 ui_* 快速路径动作"}
        return _run_ui_fast_actions(actions)
    if _is_android_target(target):
        from gui_drivers import AdbDriver

        return AdbDriver().execute(actions, target=target, annotate=annotate)

    # 动作含 cua 专有能力，或显式要求 cua，或 auto 解析为 cua → 走 cua 后端
    needs_cua = any(item["action"] in _CUA_ONLY_ACTIONS for item in actions)
    if needs_cua and not cua_driver_client.is_available():
        return {
            "ok": False,
            "error": "该动作需要 cua-driver 后端（后台控制），但未检测到 cua-driver；"
                     "请通过桌面端启动或安装 cua-driver",
        }
    resolved = _resolve_backend()
    # 逐动作路由：允许一序列内混用，但以整体后端为准（显式 backend 优先）
    backend = resolved
    for item in actions:
        if item.get("backend"):
            backend = item["backend"]
            break
    if needs_cua and backend == "pyautogui":
        backend = "cua" if cua_driver_client.is_available() else "pyautogui"
    if backend == "cua":
        return _run_actions_cua(actions)
    return _run_actions_pyautogui(actions)




def _will_use_foreground(actions: list[dict[str, Any]], *, target: str = "") -> bool:
    """本次动作序列是否会落到前台模拟（pyautogui）。

    与 `_run_actions` 的后端选择**同一口径**：
    - 安卓目标：走 ADB，不算前台输入（不抢电脑焦点）；
    - 含 cua-only 动作或解析为 cua：后台控制，不算前台；
    - 其余（显式 backend=pyautogui 或 auto 且 cua 不可用）：算前台。
    """
    if actions and all(item.get("action") in _UI_FAST_ACTIONS for item in actions):
        return False
    if _is_android_target(target):
        return False
    if any(item.get("action") in _CUA_ONLY_ACTIONS for item in actions):
        return False
    backend = _resolve_backend()
    for item in actions:
        if item.get("backend"):
            backend = item["backend"]
            break
    return backend == "pyautogui"

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _authorized(self) -> bool:
        expected = _env("COMPUTER_CONTROL_TOKEN")
        if not expected:
            return False
        header = str(self.headers.get("Authorization", ""))
        if not header.lower().startswith("bearer "):
            return False
        return hmac.compare_digest(header[7:].strip(), expected)

    def do_POST(self):
        if self.path.rstrip("/") != "/control":
            self._json_response({"ok": False, "error": "not found"}, status=404)
            return
        if not self._authorized():
            self._json_response({"ok": False, "error": "unauthorized"}, status=401)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            self._json_response({"ok": False, "error": "invalid json"}, status=400)
            return
        target = str(payload.get("target") or "").strip()
        annotate = bool(payload.get("annotate"))
        actions, error = _validate_actions(payload.get("actions"), target=target)
        if error:
            self._json_response({"ok": False, "error": error}, status=400)
            return
        # 前台输入闸门：pyautogui 会抢焦点、移动真实鼠标，必须用户已开启接管。
        # 判定口径与 `_run_actions` 的后端选择保持一致（单一来源，避免两处漂移）。
        foreground = _will_use_foreground(actions, target=target)
        if foreground and not computer_foreground_allowed():
            self._json_response(
                {
                    "ok": False,
                    "code": "needs_takeover",
                    "error": (
                        "该操作需要前台 GUI 降级（真实鼠标键盘），但用户已在桌面客户端"
                        "「设置 → 桌面客户端」关闭了「允许前台操作」。"
                        "请改用后台方式（cua）完成，或让用户临时打开该开关后重试。"
                    ),
                    "results": [],
                },
                status=200,
            )
            return

        outcome = _run_actions(actions, target=target, annotate=annotate)
        # 轨迹上报：只在前台 GUI 动作时上报（后台 cua 不画假光标）；
        # 只影响可视化，绝不影响动作结果
        try:
            if foreground:
                report_computer_activity(
                    actions,
                    list(outcome.get("results") or []),
                    foreground=True,
                )
        except Exception:  # noqa: BLE001
            logger.debug("动作轨迹上报失败（忽略）", exc_info=True)
        self._json_response(outcome)

    def _json_response(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description="Computer control worker")
    parser.add_argument("--host", default=_env("COMPUTER_CONTROL_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(_env("COMPUTER_CONTROL_PORT", str(DEFAULT_PORT))))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    if not _env("COMPUTER_CONTROL_TOKEN"):
        logger.error("COMPUTER_CONTROL_TOKEN 未配置，拒绝启动")
        raise SystemExit(1)
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    logger.info("Computer control worker listening on %s:%s", args.host, args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
