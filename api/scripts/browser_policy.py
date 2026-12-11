"""浏览器会话策略（只读 / 域名白名单）单一实现（2026-12-12）。

`browser_automation_worker.py`（云端/桌面 P0）与
`agent_workspace_browser.py`（工作区容器桥）共用同一套 origin 归一与
策略判定，避免两套实现漂移。

策略语义：
- `read_only=True`：拒绝 click/type/press/scroll/upload/download 等写动作；
  允许 navigate / snapshot / screenshot / console 等读取动作（「只读浏览」）。
- `allowed_origins`：拒绝导航到白名单外 origin，也拒绝在非白名单页面上执行动作。
  白名单按 origin（scheme + host + 非默认端口）精确匹配，不做子域通配。
"""

from __future__ import annotations

import urllib.parse
from typing import Any

#: 只读模式下拒绝的写动作。
READ_ONLY_BLOCKED_ACTIONS = frozenset(
    {
        "click",
        "type",
        "press",
        "scroll",
        "upload_file",
        "download_file",
        "click_xy",
        "type_text",
        "press_key",
    }
)


def normalize_origin(value: str) -> str:
    """归一 URL origin（scheme://host[:port]，默认端口省略）；非法返回空串。"""
    parsed = urllib.parse.urlparse(str(value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    default_port = 443 if parsed.scheme == "https" else 80
    host = parsed.hostname.lower().rstrip(".")
    try:
        port = parsed.port
    except ValueError:
        return ""
    suffix = f":{port}" if port and port != default_port else ""
    return f"{parsed.scheme}://{host}{suffix}"


def normalize_origins(values: Any) -> tuple[str, ...]:
    """把入参归一成去重、去非法的 origin 元组。"""
    if not isinstance(values, (list, tuple)):
        return ()
    normalized = (normalize_origin(item) for item in values)
    return tuple(dict.fromkeys(item for item in normalized if item))


def policy_block_reason(
    *,
    read_only: bool,
    allowed_origins: tuple[str, ...],
    action: str,
    current_url: str = "",
    target_url: str = "",
) -> str:
    """返回拒绝原因；空串表示允许。"""
    if read_only and action in READ_ONLY_BLOCKED_ACTIONS:
        return (
            "当前浏览器会话为只读模式：只允许打开/读取/截图，不允许点击、输入、"
            "按键、上传或下载。如需操作，请让用户关闭只读策略后重试。"
        )
    if allowed_origins:
        target = str(target_url or current_url or "").strip()
        origin = normalize_origin(target)
        # 空白页/非 http(s) 页面不做白名单判定；导航会在目标 URL 上判
        if origin and origin not in allowed_origins:
            return (
                "当前浏览器会话只允许访问："
                + "、".join(allowed_origins)
                + f"（目标：{origin}）"
            )
    return ""
