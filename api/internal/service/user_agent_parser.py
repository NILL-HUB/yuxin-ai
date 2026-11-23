"""User-Agent → 语义化设备信息（单一权威）。

登录记录/设备列表此前只显示 `Windows · Chrome` 这种粗粒度拼接，桌面端还把
Node 的 `process.platform`（win32）当展示值。这里统一解析成结构化字段：

    {
      "client_kind": "desktop" | "mobile" | "tablet" | "web",
      "browser": {"name": "Edge", "version": "141"},
      "os": {"name": "Windows", "version": "10.0"},
      "device_model": "Pixel 8 Pro",
      "device_label": "Edge 141 · Windows",
    }

约束：
- **纯规则、无 IO**，毫秒级，可在请求路径直接调用；
- 品牌名（Windows/Edge/iPhone…）不做翻译（专有名词），组合文案由前端用 i18n；
- UA 信息本身有上限：iOS 拿不到具体机型（只有 iPhone/iPad），Windows UA 只到
  `NT 10.0`（无法区分 10/11 的构建号）——精确信息由桌面端注册时上报
  `os_name/os_version`，不要在这里猜。
"""
from __future__ import annotations

import re
from typing import Any

_DESKTOP_CLIENT_RE = re.compile(r"yujianwo-desktop/([\d.]+)", re.IGNORECASE)
_EDGE_RE = re.compile(r"Edg(?:e|A|iOS)?/([\d.]+)", re.IGNORECASE)
_OPERA_RE = re.compile(r"OPR/([\d.]+)", re.IGNORECASE)
_SAMSUNG_RE = re.compile(r"SamsungBrowser/([\d.]+)", re.IGNORECASE)
_WECHAT_RE = re.compile(r"MicroMessenger/([\d.]+)", re.IGNORECASE)
_CHROME_RE = re.compile(r"(?:Chrome|CriOS)/([\d.]+)", re.IGNORECASE)
_FIREFOX_RE = re.compile(r"(?:Firefox|FxiOS)/([\d.]+)", re.IGNORECASE)
_SAFARI_RE = re.compile(r"Version/([\d.]+).*Safari/", re.IGNORECASE)

_WINDOWS_RE = re.compile(r"Windows NT ([\d.]+)", re.IGNORECASE)
_IOS_RE = re.compile(r"(?:iPhone|iPad|iPod).*?OS ([\d_]+)", re.IGNORECASE)
_IPAD_RE = re.compile(r"iPad")
_MAC_RE = re.compile(r"Mac OS X ([\d_]+)", re.IGNORECASE)
_ANDROID_RE = re.compile(r"Android ([\d.]+)", re.IGNORECASE)
_HARMONY_RE = re.compile(r"HarmonyOS(?:[;/\s]+([\d.]+))?", re.IGNORECASE)
_LINUX_RE = re.compile(r"Linux", re.IGNORECASE)
_CHROMEOS_RE = re.compile(r"CrOS", re.IGNORECASE)

# Android UA 里的机型：`Android 14; Pixel 8 Pro Build/UQ1A...` / `(Linux; Android 14; SM-S918B)`
_ANDROID_MODEL_RE = re.compile(
    r"Android\s+[\d.]+;\s*([^;)]+?)(?:\s+Build/[^;)]*)?\s*(?:\)|;)",
    re.IGNORECASE,
)


def _dot_version(value: str) -> str:
    return str(value or "").replace("_", ".").strip(".")


def _detect_browser(normalized: str) -> dict[str, str]:
    for name, pattern in (
        ("Edge", _EDGE_RE),
        ("Opera", _OPERA_RE),
        ("Samsung Internet", _SAMSUNG_RE),
        ("WeChat", _WECHAT_RE),
        ("Chrome", _CHROME_RE),
        ("Firefox", _FIREFOX_RE),
        ("Safari", _SAFARI_RE),
    ):
        match = pattern.search(normalized)
        if match:
            return {"name": name, "version": _dot_version(match.group(1))}
    return {"name": "", "version": ""}


def _detect_os(normalized: str) -> dict[str, str]:
    match = _WINDOWS_RE.search(normalized)
    if match:
        # UA 只有 NT 10.0，无法区分 Windows 10/11 与发布版本（22H2/25H2）。
        # 不把 `10.0` 当版本展示（会被读成 Windows 10）；精确信息由桌面端上报，
        # 浏览器会话只显示「Windows」。
        return {"name": "Windows", "version": ""}
    match = _IOS_RE.search(normalized)
    if match:
        name = "iPadOS" if _IPAD_RE.search(normalized) else "iOS"
        return {"name": name, "version": _dot_version(match.group(1))}
    match = _HARMONY_RE.search(normalized)
    if match:
        return {"name": "HarmonyOS", "version": _dot_version(match.group(1) or "")}
    match = _ANDROID_RE.search(normalized)
    if match:
        return {"name": "Android", "version": _dot_version(match.group(1))}
    match = _MAC_RE.search(normalized)
    if match:
        return {"name": "macOS", "version": _dot_version(match.group(1))}
    if _CHROMEOS_RE.search(normalized):
        return {"name": "ChromeOS", "version": ""}
    if _LINUX_RE.search(normalized):
        return {"name": "Linux", "version": ""}
    return {"name": "", "version": ""}


def _detect_model(normalized: str, os_name: str) -> str:
    if os_name in {"iOS", "iPadOS"}:
        return "iPad" if os_name == "iPadOS" else "iPhone"
    if os_name == "Android":
        match = _ANDROID_MODEL_RE.search(normalized)
        if match:
            model = match.group(1).strip()
            # `wv` / 厂商代号等噪声不值得展示
            if model and model.lower() not in {"wv", "mobile", "tablet"}:
                return model
        return "Android"
    return ""


def parse_user_agent(user_agent: str) -> dict[str, Any]:
    """解析 UA；任何异常都返回可展示的兜底结构（不抛错）。"""
    raw = str(user_agent or "").strip()
    normalized = raw.lower()
    if not normalized or normalized == "unknown":
        return {
            "client_kind": "unknown",
            "browser": {"name": "", "version": ""},
            "os": {"name": "", "version": ""},
            "device_model": "",
            "device_label": "",
        }

    os_info = _detect_os(raw)
    browser_info = _detect_browser(raw)
    model = _detect_model(raw, os_info["name"])

    desktop_match = _DESKTOP_CLIENT_RE.search(normalized)
    if desktop_match:
        client_kind = "desktop"
        browser_info = {"name": "Desktop", "version": _dot_version(desktop_match.group(1))}
    elif os_info["name"] in {"iOS", "iPadOS", "Android", "HarmonyOS"}:
        client_kind = "tablet" if os_info["name"] == "iPadOS" else "mobile"
    else:
        client_kind = "web"

    parts: list[str] = []
    if browser_info["name"] == "Desktop":
        parts.append(
            f"Desktop v{browser_info['version']}" if browser_info["version"] else "Desktop"
        )
    elif browser_info["name"]:
        name = browser_info["name"]
        parts.append(f"{name} {browser_info['version']}".strip())
    if os_info["name"]:
        parts.append(os_info["name"])
    if model and model not in {"iPhone", "iPad", "Android"}:
        parts.append(model)
    label = " · ".join(part for part in parts if part)

    return {
        "client_kind": client_kind,
        "browser": browser_info,
        "os": os_info,
        "device_model": model,
        "device_label": label,
    }
