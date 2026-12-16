"""本机 UIA 快速路径：可访问性树缓存 + 快速动作执行 + 变化门控 + 规则护栏。

定位：桌面子系统（yujianwo-worker computer）内的可选快速通道，不依赖 cua-driver /
pyautogui；供 computer_action 的新增 ui_* 动作使用。仅 Windows 且 uiautomation 可用时
真正生效；其余情况返回结构化错误（不静默降级）。

能力：
- UiStateCache：本机内存中的窗口 UI 快照（max_windows / max_layers / TTL 有界）；
- 稳定结构指纹（忽略显示值等易变文本）与严格文本指纹并存；
- 按 role+name 解析目标并校验 live 控件身份/包围盒（过期缓存拒绝执行并重观测）；
- 快速执行：Invoke(waitTime=0.02) / SetValue(waitTime=0.02)，并提供 dry-run、循环熔断；
- 变化门控截屏：Pillow 截指定窗口与上一帧做差分，返回变化 bbox/面积占比；
- NDJSON 行级计划解析（逐行 JSON 对象，忽略代码围栏/空行）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
import threading
import time
from typing import Any, Iterable

logger = logging.getLogger("ui_fast_path")

DEFAULT_WAIT_SECONDS = 0.02

CLICK_ROLES = frozenset({
    "Button", "SplitButton", "MenuItem", "Hyperlink", "CheckBox", "RadioButton",
    "TabItem", "ListItem", "TreeItem", "ComboBox", "Tab",
})
VALUE_ROLES = frozenset({"Edit", "Document", "ComboBox"})
INTERACTIVE_ROLES = frozenset(set(CLICK_ROLES) | set(VALUE_ROLES) | {"Slider", "Spinner", "Menu"})

_ZERO_WIDTH_CODES = (0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0xFEFF)
_ZERO_WIDTH_CHARS = "".join(chr(code) for code in _ZERO_WIDTH_CODES)


def clean_label(value: Any, limit: int = 200) -> str:
    """清洗控件标签：去零宽字符、压缩空白、去首尾空白、截断。"""
    text = str(value or "")
    for ch in _ZERO_WIDTH_CHARS:
        text = text.replace(ch, "")
    text = re.sub(r"\s+", " ", text).strip()
    if limit and len(text) > limit:
        text = text[:limit]
    return text


def name_key(value: Any) -> str:
    return clean_label(value).casefold()


def normalize_role(control_type_name: Any) -> str:
    role = str(control_type_name or "").strip()
    if role.endswith("Control"):
        role = role[: -len("Control")]
    return role or "Unknown"


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()


def strict_fingerprint(stream_text: str) -> str:
    return _sha1(str(stream_text or ""))


def structural_fingerprint(elements: Iterable[dict[str, Any]]) -> str:
    """只对可见交互元素的 (role, clean name, bbox) 做指纹——忽略显示值等易变文本。"""
    items: list[tuple[str, str, tuple[int, ...]]] = []
    for elem in elements or []:
        role = str(elem.get("role") or "")
        if role not in INTERACTIVE_ROLES:
            continue
        bbox = elem.get("bbox_xywh") or elem.get("bbox") or []
        try:
            bbox_t = tuple(int(v) for v in bbox)
        except Exception:
            bbox_t = ()
        items.append((role, name_key(elem.get("name")), bbox_t))
    items.sort()
    return _sha1(json.dumps(items, ensure_ascii=False))


def resolve_target(elements: Iterable[dict[str, Any]], name: str, action: str = "click",
                   role: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """按 name（+可选 role）解析交互目标；校验动作与角色匹配；重名返回 ambiguous。"""
    target_name = name_key(name)
    if not target_name:
        return None, "empty_name"
    allowed_roles = VALUE_ROLES if action == "set_value" else CLICK_ROLES
    want_role = normalize_role(role) if role else ""
    matches: list[dict[str, Any]] = []
    for elem in elements or []:
        if name_key(elem.get("name")) != target_name:
            continue
        elem_role = str(elem.get("role") or "")
        if want_role and elem_role != want_role:
            continue
        matches.append(elem)
    if not matches:
        return None, "element_not_found"
    allowed = [e for e in matches if str(e.get("role") or "") in allowed_roles]
    if not allowed:
        return None, "role_not_allowed"
    if len(allowed) > 1:
        # 同 name/role 多个，优先唯一 id 最小者会导致歧义误点——拒绝，要求调用方给 role 或先重观测
        return None, "ambiguous_target"
    return allowed[0], ""


class UiStateCache:
    """本机窗口 UI 快照缓存（有界：窗口数/层数/TTL；内存只存结构化文本与元素表）。"""

    def __init__(self, max_windows: int = 8, max_layers: int = 2, ttl_seconds: float = 600.0):
        self.max_windows = max(1, int(max_windows))
        self.max_layers = max(1, int(max_layers))
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._windows: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._version = 0

    def put(self, key: str, layer: dict[str, Any]) -> dict[str, Any]:
        key = str(key)
        now = time.time()
        with self._lock:
            self._version += 1
            stored = dict(layer)
            stored["version"] = self._version
            stored["cached_at"] = now
            entry = self._windows.get(key) or {"layers": [], "last_used_at": now}
            layers = list(entry.get("layers") or [])
            layers.append(stored)
            layers = layers[-self.max_layers:]
            self._windows[key] = {"layers": layers, "last_used_at": now}
            self._evict_locked()
            return stored

    def current(self, key: str) -> dict[str, Any] | None:
        key = str(key)
        now = time.time()
        with self._lock:
            entry = self._windows.get(key)
            if not entry:
                return None
            if self.ttl_seconds and now - float(entry.get("last_used_at") or 0) > self.ttl_seconds:
                self._windows.pop(key, None)
                return None
            layers = entry.get("layers") or []
            if not layers:
                self._windows.pop(key, None)
                return None
            layer = layers[-1]
            created = float(layer.get("created_at") or 0) or float(entry.get("last_used_at") or 0)
            if self.ttl_seconds and now - created > self.ttl_seconds:
                self._windows.pop(key, None)
                return None
            entry["last_used_at"] = now
            return layer

    def _evict_locked(self) -> None:
        while len(self._windows) > self.max_windows:
            oldest = min(self._windows, key=lambda k: float(self._windows[k].get("last_used_at") or 0))
            self._windows.pop(oldest, None)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "windows": len(self._windows),
                "layers": sum(len(entry.get("layers") or []) for entry in self._windows.values()),
                "max_windows": self.max_windows,
                "max_layers": self.max_layers,
                "ttl_seconds": self.ttl_seconds,
            }

    def clear(self) -> None:
        with self._lock:
            self._windows.clear()


class LoopGuard:
    """连续相同变更动作熔断（第 max_repeat+1 次拒绝）；非变更动作应 reset。"""

    def __init__(self, max_repeat: int = 2):
        self.max_repeat = max(1, int(max_repeat))
        self._last: Any = None
        self._repeat = 0

    def allow(self, signature: Any) -> bool:
        if signature == self._last:
            self._repeat += 1
        else:
            self._last = signature
            self._repeat = 1
        return self._repeat <= self.max_repeat

    def reset(self) -> None:
        self._last = None
        self._repeat = 0


def diff_roi(prev_image: Any, cur_image: Any, threshold: int = 12):
    """两帧 PIL 图差异框（像素差 > threshold 的包围盒）；无变化返回 None。"""
    try:
        from PIL import ImageChops
    except Exception:  # noqa: BLE001
        raise RuntimeError("Pillow 未安装，无法计算变化区域")
    if prev_image is None or cur_image is None:
        return None
    if tuple(prev_image.size) != tuple(cur_image.size):
        return (0, 0, int(cur_image.size[0]), int(cur_image.size[1]))
    try:
        diff = ImageChops.difference(prev_image.convert("RGB"), cur_image.convert("RGB")).convert("L")
    except Exception:
        return None
    mask = diff.point(lambda p: 255 if p > int(threshold) else 0)
    return mask.getbbox()


class RoiGateStore:
    """每窗口保存上一帧截图用于变化门控（有界条目数 + TTL）。"""

    def __init__(self, max_entries: int = 8, ttl_seconds: float = 300.0):
        self.max_entries = max(1, int(max_entries))
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._items: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def update(self, key: str, image: Any, threshold: int = 12) -> dict[str, Any]:
        key = str(key)
        now = time.time()
        with self._lock:
            self._purge_locked(now)
            prev = self._items.get(key)
            self._items[key] = {"image": image, "at": now}
            self._purge_locked(now)
        if prev is None:
            return {"changed": True, "first_frame": True, "bbox": None, "roi_fraction": None}
        try:
            bbox = diff_roi(prev.get("image"), image, threshold)
        except Exception as exc:  # noqa: BLE001
            return {"changed": True, "first_frame": False, "bbox": None, "roi_fraction": None, "error": str(exc)[:120]}
        width, height = getattr(image, "size", (0, 0))
        area = max(1, int(width) * int(height))
        if bbox is None:
            return {"changed": False, "first_frame": False, "bbox": None, "roi_fraction": 0.0}
        roi_area = max(0, int(bbox[2]) - int(bbox[0])) * max(0, int(bbox[3]) - int(bbox[1]))
        return {"changed": True, "first_frame": False, "bbox": list(bbox), "roi_fraction": round(roi_area / area, 6)}

    def _purge_locked(self, now: float) -> None:
        if self.ttl_seconds:
            expired = [k for k, v in self._items.items() if now - float(v.get("at") or 0) > self.ttl_seconds]
            for k in expired:
                self._items.pop(k, None)
        while len(self._items) > self.max_entries:
            oldest = min(self._items, key=lambda k: float(self._items[k].get("at") or 0))
            self._items.pop(oldest, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


def parse_ndjson_actions(text: str) -> list[dict[str, Any]]:
    """解析 NDJSON 动作计划：每行一个 JSON 对象；忽略空行与 ``` 围栏。错误抛 ValueError。"""
    actions: list[dict[str, Any]] = []
    for lineno, raw in enumerate(str(text or "").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("```"):
            continue
        try:
            obj = json.loads(line)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"line {lineno}: invalid JSON: {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"line {lineno}: action must be a JSON object")
        actions.append(obj)
    return actions


UI_FAST_ACTIONS = frozenset({
    "ui_observe", "ui_click", "ui_set_value", "ui_execute_plan", "ui_screenshot_change",
})


def _bbox_xywh(bbox: Any) -> list[int]:
    try:
        l, t, r, b = [int(v) for v in bbox]
    except Exception:
        return [0, 0, 0, 0]
    return [l, t, max(0, r - l), max(0, b - t)]


def _line_text(eid: int, elem: dict[str, Any]) -> str:
    parts = [f"[{eid}] {elem.get('role') or 'Unknown'}", f'"{clean_label(elem.get("name"), 120)}"']
    x, y, w, h = elem.get("bbox_xywh") or [0, 0, 0, 0]
    parts.append(f"@{int(x)},{int(y)},{int(w)}x{int(h)}")
    if elem.get("role") in INTERACTIVE_ROLES:
        parts.append("interactive")
    if not elem.get("enabled", True):
        parts.append("disabled")
    if elem.get("value"):
        parts.append('val="' + clean_label(elem.get("value"), 80) + '"')
    return " ".join(parts)


def build_stream_from_nodes(nodes: list[dict[str, Any]], window_title: str,
                            window_rect: list[int]) -> dict[str, Any]:
    """UIA 原始节点 → 可见结构化文本流（过滤离屏/零尺寸/窗口外节点）。纯逻辑可单测。"""
    try:
        wl, wt, wr, wb = [int(v) for v in (window_rect or [0, 0, 0, 0])[:4]]
    except Exception:
        wl = wt = wr = wb = 0
    elements: list[dict[str, Any]] = []
    for node in nodes or []:
        if node.get("offscreen"):
            continue
        bbox = node.get("bbox") or [0, 0, 0, 0]
        try:
            l, t, r, b = [int(v) for v in bbox]
        except Exception:
            continue
        if r - l <= 0 or b - t <= 0:
            continue
        if window_rect and (r <= wl or l >= wr or b <= wt or t >= wb):
            continue
        role = normalize_role(node.get("role") or node.get("role_raw") or "")
        name = clean_label(node.get("name"), 120)
        value = clean_label(node.get("value"), 80) if role in VALUE_ROLES else ""
        interactive = role in INTERACTIVE_ROLES
        if not name and not value and not interactive:
            continue
        elem = {
            "id": len(elements),
            "path": str(node.get("path") or node.get("index") or len(elements)),
            "role": role,
            "name": name,
            "value": value,
            "bbox_xywh": _bbox_xywh(bbox),
            "enabled": bool(node.get("enabled", True)),
            "interactive": interactive,
            "automation_id": str(node.get("automation_id") or ""),
        }
        elem["line"] = _line_text(elem["id"], elem)
        elements.append(elem)
    header = 'WINDOW "' + clean_label(window_title, 80) + '" rect=' + json.dumps(list(window_rect or []))
    stream_text = header + chr(10) + chr(10).join(e["line"] for e in elements)
    lines = {e["id"]: e for e in elements}
    return {
        "stream_text": stream_text,
        "elements": elements,
        "lines": lines,
        "stats": {"elements": len(elements), "chars": len(stream_text)},
    }


def normalize_ui_action(raw: Any) -> tuple[dict[str, Any] | None, str]:
    """规范化自定义 ui_click/ui_set_value 动作（供 worker 校验与计划步骤核验）。"""
    if not isinstance(raw, dict):
        return None, "动作必须是对象"
    action = str(raw.get("action") or "").strip().lower()
    action = {"ui_click": "click", "ui_set_value": "set_value"}.get(action, action)
    if action not in {"click", "set_value"}:
        return None, "ui_* 动作只支持 click/set_value（或由 ui_execute_plan 承载）"
    name = clean_label(raw.get("name"))
    if not name:
        return None, "需要 name（目标控件显示名称）"
    role = normalize_role(raw.get("role")) if raw.get("role") else ""
    step: dict[str, Any] = {"action": action, "name": name, "dry_run": bool(raw.get("dry_run"))}
    if role:
        step["role"] = role
    if action == "set_value":
        text = str(raw.get("text") if raw.get("text") is not None else raw.get("value") or "")
        if not text:
            return None, "ui_set_value 需要 text"
        if len(text) > 4000:
            return None, "text 超过长度上限 4000"
        step["text"] = text
    return step, ""


def uia_unavailable_reason() -> str:
    if sys.platform != "win32":
        return "UIA 快速路径仅支持 Windows"
    try:
        import uiautomation  # noqa: F401
        import win32gui  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return "UIA 快速路径不可用（缺少 uiautomation/pywin32）: " + str(exc)[:120]
    return ""


def _enum_windows() -> list[dict[str, Any]]:
    import win32gui
    import win32process

    items: list[dict[str, Any]] = []

    def _cb(hwnd: int, _extra: Any) -> None:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return
            title = str(win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return
            rect = win32gui.GetWindowRect(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            items.append({
                "hwnd": hwnd,
                "pid": int(pid or 0),
                "title": title,
                "class_name": str(win32gui.GetClassName(hwnd) or ""),
                "rect": list(rect),
                "area": max(0, int(rect[2]) - int(rect[0])) * max(0, int(rect[3]) - int(rect[1])),
            })
        except Exception:
            return

    win32gui.EnumWindows(_cb, None)
    return items


def resolve_window_hwnd(*, hwnd: Any = None, pid: Any = None, window_id: Any = None,
                        title: Any = None) -> tuple[int | None, str]:
    """解析目标窗口 hwnd：显式 hwnd > window_id（整型 HWND）> pid > title；都没给才用当前前台窗口。

    显式选择器给了却解析不到时返回错误，绝不静默回退到前台窗口（避免误操作用户当前窗口）。
    """
    try:
        import win32gui
    except Exception as exc:  # noqa: BLE001
        return None, "win32gui 不可用: " + str(exc)[:100]
    errors: list[str] = []
    explicit_handle = False
    for raw in (hwnd, window_id):
        if raw in (None, ""):
            continue
        explicit_handle = True
        try:
            candidate = int(raw)
        except (TypeError, ValueError):
            errors.append(f"窗口句柄需为整数: {raw!r}")
            continue
        try:
            if candidate > 0 and win32gui.IsWindow(candidate):
                return candidate, ""
        except Exception:
            pass
        errors.append(f"窗口句柄无效: {candidate}")
    if explicit_handle:
        return None, "；".join(errors[:3])
    if pid not in (None, ""):
        try:
            want_pid = int(pid)
        except (TypeError, ValueError):
            return None, "pid 需要整数"
        windows = _enum_windows()
        matches = [w for w in windows if w.get("pid") == want_pid]
        if matches:
            best = max(matches, key=lambda w: w.get("area", 0))
            return int(best["hwnd"]), ""
        return None, f"找不到 pid={want_pid} 的可见窗口"
    if title:
        key = clean_label(title).casefold()
        windows = _enum_windows()
        matches = [w for w in windows if key in clean_label(w.get("title", "")).casefold()]
        if matches:
            best = max(matches, key=lambda w: w.get("area", 0))
            return int(best["hwnd"]), ""
        return None, f"找不到标题包含「{clean_label(title)}」的窗口"
    fg = 0
    try:
        fg = int(win32gui.GetForegroundWindow() or 0)
    except Exception:
        fg = 0
    if fg and win32gui.IsWindow(fg):
        return fg, ""
    return None, "没有可用的前台窗口"


def capture_uia_tree(hwnd: int, *, max_nodes: int = 3000, max_depth: int = 32) -> dict[str, Any]:
    """采集窗口 UIA 树原始节点（供 build_stream_from_nodes 使用）。"""
    import uiautomation as auto
    import win32gui

    root = auto.ControlFromHandle(hwnd)
    title = str(win32gui.GetWindowText(hwnd) or "")
    window_rect = list(win32gui.GetWindowRect(hwnd))
    nodes: list[dict[str, Any]] = []
    truncated = False
    stack: list[tuple[Any, str, int, int | None]] = [(root, "", 0, None)]
    while stack:
        control, path, depth, parent_index = stack.pop()
        if len(nodes) >= max_nodes:
            truncated = True
            break
        index = len(nodes)
        role = "Unknown"
        role_raw = ""
        name = ""
        bbox = [0, 0, 0, 0]
        enabled = False
        offscreen = False
        value = ""
        automation_id = ""
        try:
            role_raw = str(control.ControlTypeName or "")
            role = normalize_role(role_raw)
        except Exception:
            pass
        try:
            name = str(control.Name or "")
        except Exception:
            pass
        try:
            rect = control.BoundingRectangle
            bbox = [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]
        except Exception:
            bbox = [0, 0, 0, 0]
        try:
            enabled = bool(control.IsEnabled)
        except Exception:
            enabled = False
        try:
            offscreen = bool(control.IsOffscreen)
        except Exception:
            offscreen = False
        if role in VALUE_ROLES:
            try:
                pat = control.GetValuePattern()
                value = str(getattr(pat, "Value", "") if pat else "")[:200]
            except Exception:
                value = ""
        try:
            automation_id = str(control.AutomationId or "")
        except Exception:
            automation_id = ""
        nodes.append({
            "index": index,
            "path": path or "root",
            "parent_index": parent_index,
            "depth": depth,
            "role": role,
            "role_raw": role_raw,
            "name": name,
            "value": value,
            "automation_id": automation_id,
            "bbox": bbox,
            "enabled": enabled,
            "offscreen": offscreen,
            "interactive": role in INTERACTIVE_ROLES,
        })
        if depth < max_depth:
            try:
                children = control.GetChildren()
            except Exception:
                children = []
            for child_index in range(len(children) - 1, -1, -1):
                child_path = str(child_index) if not path else f"{path}.{child_index}"
                stack.append((children[child_index], child_path, depth + 1, index))
    return {"title": title, "window_rect": window_rect, "nodes": nodes, "truncated": truncated}


def observe_window(*, hwnd: Any = None, pid: Any = None, window_id: Any = None,
                   title: Any = None) -> tuple[dict[str, Any] | None, str]:
    """采集窗口 → 结构化文本流层（含严格/结构双指纹）。失败返回 (None, 错误)。"""
    reason = uia_unavailable_reason()
    if reason:
        return None, reason
    target_hwnd, err = resolve_window_hwnd(hwnd=hwnd, pid=pid, window_id=window_id, title=title)
    if target_hwnd is None:
        return None, err
    t0 = time.perf_counter()
    try:
        raw = capture_uia_tree(target_hwnd)
    except Exception as exc:  # noqa: BLE001
        return None, "UIA 采集失败: " + type(exc).__name__ + ": " + str(exc)[:160]
    t1 = time.perf_counter()
    stream = build_stream_from_nodes(raw["nodes"], raw["title"], raw["window_rect"])
    t2 = time.perf_counter()
    layer = {
        "key": str(target_hwnd),
        "hwnd": int(target_hwnd),
        "title": raw["title"],
        "window_rect": raw["window_rect"],
        "stream_text": stream["stream_text"],
        "elements": stream["elements"],
        "lines": stream["lines"],
        "fingerprint": strict_fingerprint(stream["stream_text"]),
        "structural_fingerprint": structural_fingerprint(stream["elements"]),
        "created_at": time.time(),
        "capture_ms": round((t1 - t0) * 1000.0, 1),
        "serialize_ms": round((t2 - t1) * 1000.0, 1),
        "truncated": bool(raw.get("truncated")),
        "stats": stream["stats"],
    }
    return layer, ""


def _control_bbox_xywh(ctrl: Any) -> list[int]:
    rect = ctrl.BoundingRectangle
    return [int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top)]


def _resolve_control(hwnd: int, path: Any) -> Any:
    import uiautomation as auto

    ctrl = auto.ControlFromHandle(hwnd)
    if not path or str(path) == "root":
        return ctrl
    for part in str(path).split("."):
        idx = int(part)
        children = ctrl.GetChildren()
        ctrl = children[idx]
    return ctrl


def _verify_live_target(ctrl: Any, target: dict[str, Any], tolerance: int = 8) -> tuple[bool, str]:
    """动作前身份校验：live 控件 role/name 必须与缓存层一致，bbox 漂移不超过容差。"""
    try:
        live_role = normalize_role(ctrl.ControlTypeName)
        live_name = clean_label(ctrl.Name)
    except Exception as exc:  # noqa: BLE001
        return False, "读取控件身份失败: " + type(exc).__name__
    if live_role != target.get("role") or name_key(live_name) != name_key(target.get("name")):
        return False, f"控件身份不匹配（缓存 {target.get('role')}:{target.get('name')}，实际 {live_role}:{live_name}）"
    try:
        live_bbox = _control_bbox_xywh(ctrl)
    except Exception as exc:  # noqa: BLE001
        return False, "读取控件位置失败: " + type(exc).__name__
    cached_bbox = target.get("bbox_xywh") or [0, 0, 0, 0]
    if len(cached_bbox) != 4:
        return False, "缓存控件缺少位置信息"
    for i in range(4):
        if abs(int(live_bbox[i]) - int(cached_bbox[i])) > tolerance:
            return False, "控件位置已变化（缓存过期）"
    return True, ""


def _invoke_control(ctrl: Any, wait_time: float) -> tuple[bool, str, str]:
    errors: list[str] = []
    for getter_name, method_name, label in (
        ("GetInvokePattern", "Invoke", "invoke"),
        ("GetSelectionItemPattern", "Select", "selection"),
        ("GetTogglePattern", "Toggle", "toggle"),
        ("GetLegacyIAccessiblePattern", "DoDefaultAction", "legacy"),
    ):
        getter = getattr(ctrl, getter_name, None)
        if getter is None:
            continue
        try:
            pattern = getter()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{label}:get:{type(exc).__name__}")
            continue
        if pattern is None:
            continue
        method = getattr(pattern, method_name, None)
        if method is None:
            continue
        try:
            try:
                result = method(waitTime=wait_time)
            except TypeError:
                result = method()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{label}:{type(exc).__name__}:{str(exc)[:80]}")
            continue
        if result is False:
            errors.append(f"{label}:False")
            continue
        return True, "", label
    return False, "; ".join(errors)[:300] or "控件不支持 Invoke/Selection/Toggle", ""


def _set_control_value(ctrl: Any, text: str, wait_time: float) -> tuple[bool, str]:
    getter = getattr(ctrl, "GetValuePattern", None)
    if getter is None:
        return False, "控件不支持 ValuePattern"
    try:
        pattern = getter()
    except Exception as exc:  # noqa: BLE001
        return False, "获取 ValuePattern 失败: " + type(exc).__name__
    if pattern is None:
        return False, "控件不支持 ValuePattern"
    method = getattr(pattern, "SetValue", None)
    if method is None:
        return False, "ValuePattern 缺少 SetValue"
    try:
        try:
            result = method(text, waitTime=wait_time)
        except TypeError:
            result = method(text)
    except Exception as exc:  # noqa: BLE001
        return False, f"SetValue 失败: {type(exc).__name__}: {str(exc)[:120]}"
    if result is False:
        return False, "SetValue 返回 False"
    return True, ""


def _target_error_text(reason: str, name: str, action: str) -> str:
    if reason == "element_not_found":
        return f"未找到名称匹配「{name}」的控件"
    if reason == "role_not_allowed":
        return f"控件「{name}」的角色不允许执行 {action}"
    if reason == "ambiguous_target":
        return f"名称「{name}」匹配到多个控件，请补充 role 或改用其它动作"
    return reason


def execute_ui_action(hwnd: int, action: Any, layer: Any, *,
                      dry_run: bool = False, wait_time: float = DEFAULT_WAIT_SECONDS) -> dict[str, Any]:
    """在缓存的文本流层上解析目标 + 动作前实时身份校验 + UIA 快速执行。"""
    t0 = time.perf_counter()
    normalized, err = normalize_ui_action(action)
    if err or normalized is None:
        return {"ok": False, "code": "invalid_action", "error": err or "动作格式无效",
                "action_source": "uia_fast", "backend": "uia_fast"}
    act = normalized["action"]
    name = normalized["name"]
    elements = list(layer.get("elements") or []) if isinstance(layer, dict) else []
    target, reason = resolve_target(elements, name, act, normalized.get("role"))
    if target is None or reason:
        return {
            "ok": False,
            "code": reason or "element_not_found",
            "error": _target_error_text(reason or "element_not_found", name, act),
            "action": act,
            "name": name,
            "role": normalized.get("role", ""),
            "action_source": "uia_fast",
            "backend": "uia_fast",
        }
    matched = {
        "id": target.get("id"),
        "role": target.get("role"),
        "name": target.get("name"),
        "bbox_xywh": target.get("bbox_xywh"),
        "path": target.get("path"),
    }
    if dry_run or normalized.get("dry_run"):
        return {
            "ok": True,
            "dry_run": True,
            "simulated": True,
            "action": act,
            "name": name,
            "matched": matched,
            "backend": "uia_fast",
            "action_source": "uia_fast",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    unavailable = uia_unavailable_reason()
    if unavailable:
        return {"ok": False, "code": "uia_unavailable", "error": unavailable, "action": act,
                "matched": matched, "action_source": "uia_fast", "backend": "uia_fast"}
    try:
        ctrl = _resolve_control(hwnd, target.get("path"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "stale_cache",
                "error": "无法重新定位目标控件（缓存过期）: " + type(exc).__name__,
                "action": act, "matched": matched, "action_source": "uia_fast", "backend": "uia_fast"}
    live_ok, detail = _verify_live_target(ctrl, target)
    if not live_ok:
        return {"ok": False, "code": "stale_cache", "error": detail, "action": act,
                "matched": matched, "action_source": "uia_fast", "backend": "uia_fast"}
    try:
        if act == "click":
            ok, detail, method = _invoke_control(ctrl, wait_time)
        else:
            ok, detail = _set_control_value(ctrl, str(normalized.get("text") or ""), wait_time)
            method = "set_value"
    except Exception as exc:  # noqa: BLE001
        ok, detail, method = False, type(exc).__name__ + ": " + str(exc)[:160], ""
    elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
    if not ok:
        return {"ok": False, "code": "execute_failed", "error": detail or "控件执行失败",
                "action": act, "matched": matched, "elapsed_ms": elapsed,
                "action_source": "uia_fast", "backend": "uia_fast"}
    out: dict[str, Any] = {
        "ok": True,
        "action": act,
        "matched": matched,
        "method": method,
        "backend": "uia_fast",
        "action_source": "uia_fast",
        "elapsed_ms": elapsed,
    }
    if act == "set_value":
        out["text_length"] = len(str(normalized.get("text") or ""))
    return out


def _root_window(hwnd: int) -> int:
    import win32gui

    try:
        return int(win32gui.GetAncestor(int(hwnd), 2) or hwnd)
    except Exception:
        return int(hwnd)


def _window_occluded(hwnd: int, rect: list[int]) -> bool:
    """采样窗口内部 3x3 点，判断窗口是否被其它窗口遮挡（含最小化/移出屏幕）。"""
    import win32gui

    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return True
    root = _root_window(hwnd)
    inset_x = max(6, int(width * 0.15))
    inset_y = max(6, int(height * 0.15))
    xs = [left + inset_x, left + width // 2, right - inset_x]
    ys = [top + inset_y, top + height // 2, bottom - inset_y]
    for x in xs:
        for y in ys:
            try:
                hit = win32gui.WindowFromPoint((int(x), int(y)))
                if not hit:
                    return True
                if _root_window(hit) != root:
                    return True
            except Exception:
                return True
    return False


def _print_window_capture(hwnd: int, width: int, height: int) -> Any | None:
    """PrintWindow(PW_RENDERFULLCONTENT) 抓窗口自身内容（遮挡场景兜底；UWP 可能滞后）。"""
    try:
        import ctypes

        import win32gui
        import win32ui
        from PIL import Image
    except Exception:
        return None
    hdc = None
    src = None
    mem = None
    bmp = None
    try:
        hdc = win32gui.GetWindowDC(int(hwnd))
        src = win32ui.CreateDCFromHandle(hdc)
        mem = src.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(src, int(width), int(height))
        mem.SelectObject(bmp)
        ok = ctypes.windll.user32.PrintWindow(int(hwnd), mem.GetSafeHdc(), 2)
        if not ok:
            return None
        bits = bmp.GetBitmapBits(True)
        image = Image.frombuffer("RGB", (int(width), int(height)), bits, "raw", "BGRX", 0, 1).copy()
        extrema = image.getextrema()
        if all(channel[1] == 0 for channel in extrema):
            return None
        return image
    except Exception:
        return None
    finally:
        for closer in (
            lambda: mem.DeleteDC() if mem is not None else None,
            lambda: src.DeleteDC() if src is not None else None,
            lambda: win32gui.ReleaseDC(int(hwnd), hdc) if hdc is not None else None,
            lambda: win32gui.DeleteObject(bmp.GetHandle()) if bmp is not None else None,
        ):
            try:
                closer()
            except Exception:
                pass


def window_screenshot(hwnd: int) -> tuple[Any, list[int], dict[str, Any]]:
    """截取窗口矩形并标注采集方式/可靠性。

    - 窗口未被遮挡：PIL ImageGrab 截取屏幕对应矩形（快、准）；
    - 被遮挡：PrintWindow(PW_RENDERFULLCONTENT) 抓窗口自身内容（不采遮挡窗口；
      部分 UWP/硬件加速窗口可能返回滞后帧，标 reliable=False）；
    - PrintWindow 失败：退回屏幕抓取并明确标 reliable=False + warning。
    """
    from PIL import ImageGrab
    import win32gui

    if not win32gui.IsWindow(int(hwnd)):
        raise RuntimeError("窗口句柄无效")
    if win32gui.IsIconic(int(hwnd)):
        raise RuntimeError("窗口已最小化，无法截屏")
    rect = [int(v) for v in win32gui.GetWindowRect(int(hwnd))]
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise RuntimeError("窗口尺寸无效")
    occluded = _window_occluded(int(hwnd), rect)
    if not occluded:
        try:
            image = ImageGrab.grab(bbox=(left, top, right, bottom))
            return image.convert("RGB"), rect, {
                "capture_method": "screen_grab",
                "occluded": False,
                "reliable": True,
            }
        except Exception:
            image = _print_window_capture(int(hwnd), width, height)
            if image is not None:
                return image, rect, {
                    "capture_method": "printwindow",
                    "occluded": False,
                    "reliable": False,
                    "warning": "屏幕抓取失败，退回 PrintWindow 抓取窗口内容",
                }
            raise RuntimeError("窗口截屏失败")
    image = _print_window_capture(int(hwnd), width, height)
    if image is not None:
        return image, rect, {
            "capture_method": "printwindow",
            "occluded": True,
            "reliable": False,
            "warning": "目标窗口被遮挡，使用 PrintWindow 抓取窗口自身内容；部分 UWP/硬件加速窗口可能返回滞后帧",
        }
    try:
        image = ImageGrab.grab(bbox=(left, top, right, bottom))
        return image.convert("RGB"), rect, {
            "capture_method": "screen_grab_occluded",
            "occluded": True,
            "reliable": False,
            "warning": "目标窗口被遮挡且 PrintWindow 抓取失败，截屏可能包含遮挡窗口内容",
        }
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("窗口截屏失败: " + type(exc).__name__) from exc


def screenshot_change(hwnd: int, store: RoiGateStore, *, threshold: int = 12) -> dict[str, Any]:
    """变化门控截屏：先截窗口，再与基线 diff，只返回变化 ROI。"""
    t0 = time.perf_counter()
    try:
        image, rect, capture_meta = window_screenshot(hwnd)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "screenshot_failed",
                "error": f"窗口截屏失败: {type(exc).__name__}: {str(exc)[:120]}"}
    t1 = time.perf_counter()
    try:
        info = store.update(str(hwnd), image, int(threshold))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "diff_failed",
                "error": f"截屏差异计算失败: {type(exc).__name__}: {str(exc)[:120]}"}
    t2 = time.perf_counter()
    out = dict(info)
    out.update({
        "ok": True,
        "hwnd": int(hwnd),
        "rect": rect,
        "threshold": int(threshold),
        "capture_ms": round((t1 - t0) * 1000.0, 1),
        "diff_ms": round((t2 - t1) * 1000.0, 1),
    })
    out.update(capture_meta)
    return out
