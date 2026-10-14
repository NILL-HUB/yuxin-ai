"""草稿发布执行（用户电脑上、带登录态；半自动默认）。

**分工**：服务端只做编排（校验草稿、解析本机路径、经设备通道下发）；**打开发布页、上传成片、
填标题/正文/话题、决定是否点发布**都在用户电脑上执行（登录态在 Electron persist 分区，
数据中心 IP 是平台风控高危）。

**默认半自动**：填好内容后**停在发布按钮前**，返回"已就绪"让用户自己点；用户可在桌面端
设置里开 `auto_submit`。这条语义是刻意的——平台对自动化发布有限制，账号风险应由用户决定。
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any

from internal.service.desktop_bridge_resolver import resolve_desktop_bridge

logger = logging.getLogger(__name__)

__all__ = ["publish_draft"]

_PUBLISH_TIMEOUT_SEC = 900  # 上传大文件 + 页面交互，给足超时


def publish_draft(*, account_id: Any, draft: dict[str, Any], auto_submit: bool = False) -> dict[str, Any]:
    """把草稿交给用户电脑上的发布流程执行。"""
    resolved = resolve_desktop_bridge(account_id, purpose="/platform")
    if not resolved:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备：发布需要在你自己的电脑上带登录态执行，请打开桌面客户端",
        }
    bridge_url, bridge_token = resolved
    endpoint = str(bridge_url).rstrip("/") + "/platform"

    payload = {
        "action": "publish",
        "platform": draft.get("platform") or "xhs",
        "local_path": str(draft.get("local_path") or ""),
        "title": str(draft.get("title") or ""),
        "caption": str(draft.get("caption") or ""),
        "topics": list(draft.get("topics") or []),
        "auto_submit": bool(auto_submit),
    }
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {bridge_token}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_PUBLISH_TIMEOUT_SEC) as response:
            result = json.loads(response.read().decode("utf-8", errors="replace") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            error_payload = {"error": str(exc)}
        if exc.code in {401, 502, 503, 504}:
            return {
                "ok": False,
                "unavailable": True,
                "error": f"本机发布通道不可用（HTTP {exc.code}）：{error_payload.get('error', '')}",
            }
        return {"ok": False, "error": error_payload.get("error", str(exc))}
    except Exception as exc:  # noqa: BLE001
        logger.info("调用本机发布流程失败: %s", exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}

    if not result.get("ok"):
        error = str(result.get("error") or "发布失败")
        if error.startswith("login_required"):
            return {
                "ok": False,
                "login_required": True,
                "error": "平台登录已失效：请在桌面客户端重新扫码后重试",
                "user_action": {"type": "platform_login", "platform": payload["platform"]},
            }
        return {"ok": False, "error": error, "attempts": result.get("attempts") or []}

    return {
        "ok": True,
        "submitted": bool(result.get("submitted")),
        "published_url": str(result.get("published_url") or ""),
        "message": str(result.get("message") or ""),
        "screenshot_base64": str(result.get("screenshot_base64") or ""),
    }
