"""平台「我的作品」抓取（桌面端带登录态执行 → 服务端解析 → 可选入库）。

**分工（为什么这么切）**：
- **浏览在用户电脑上**：数据中心 IP + headless 浏览器是平台风控高危特征；登录态就在桌面端
  Electron 的 `persist:` 分区里，直接复用，不必把 cookie 往返传递。
- **解析在服务端**：客户端是编译产物（asar / PyInstaller exe），平台页面结构一变就要重新发包；
  把解析留在服务端可随改随生效（这也是 `resolve_video_urls` 一贯的做法）。
- **入库/出画像复用既有链路**：本服务只负责「拿到自己账号的作品链接」；下载入库与风格画像
  统一由 `video_style_learn`（`links` 多链接入参）完成——**不新建第二套风格学习实现**。

通道：服务端 → `resolve_desktop_bridge` → bridge `/platform`（主进程进程内处理，见
`desktop/bridge.js` 的 handler 支持与 `desktop/main.js::fetchPlatformWorks`）。
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any

from internal.service.desktop_bridge_resolver import resolve_desktop_bridge
from internal.service.platform_session_service import get_platform_spec

logger = logging.getLogger(__name__)

__all__ = ["fetch_platform_note_video", "fetch_platform_works", "parse_works_payload"]

# 抓取是「打开页面 + 等渲染」的秒级～十秒级任务，给足超时但不需要渲染级的长超时
_WORKS_TIMEOUT_SEC = 120


def _post_bridge(*, endpoint: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {token}",
        },
    )
    with urllib.request.urlopen(request, timeout=_WORKS_TIMEOUT_SEC) as response:
        raw = response.read().decode("utf-8", errors="replace")
        return json.loads(raw or "{}")


def parse_works_payload(result: dict[str, Any]) -> dict[str, Any]:
    """把桌面端回传的**原始信号**归一为作品列表（纯函数，便于单测）。

    输入：`{note_links: [...], titles: [...], ssr: str|null, page_text: str}`；
    输出：`{works: [{note_id, url, title?}], note_count, source_url}`。
    标题按出现顺序与链接**不对齐**（DOM 顺序与链接顺序可能不一致），故只做「有则带上」的
    宽松匹配：标题数 ≥ 链接数时按序配对，否则留空由模型/服务端从详情页取。
    """
    links = [str(item or "").strip() for item in (result.get("note_links") or [])]
    titles = [str(item or "").strip() for item in (result.get("titles") or [])]
    works: list[dict[str, Any]] = []
    # 按 **note_id** 去重：同一条笔记常带不同追踪参数、且有 explore / discovery 两种链接形态，
    # 按整串去重会把同一条作品算两次。
    seen: set[str] = set()
    for link in links:
        if not link:
            continue
        note_id = link.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
        if not note_id or note_id in seen:
            continue
        seen.add(note_id)
        works.append({"note_id": note_id, "url": link})
    if len(titles) >= len(works):
        for index, work in enumerate(works):
            title = titles[index] if index < len(titles) else ""
            if title and len(title) > 1:
                work["title"] = title
    return {
        "works": works,
        "note_count": len(works),
        "source_url": str(result.get("source_url") or ""),
    }


def fetch_platform_works(*, account_id: Any, platform: str) -> dict[str, Any]:
    """抓取该账号在某平台的「我的作品」链接（浏览在用户电脑上、带登录态分区执行）。

    Returns:
        `{ok, platform, works, note_count, links, hint}`；失败时带
        `login_required=True`（提示扫码）或 `unavailable=True`（桌面通道不可用）。
    """
    spec = get_platform_spec(platform)
    resolved = resolve_desktop_bridge(account_id, purpose="/platform")
    if not resolved:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备：抓取「我的作品」需要在你自己的电脑上带登录态打开平台页面"
            "（请打开桌面客户端后重试）",
        }
    bridge_url, bridge_token = resolved
    endpoint = str(bridge_url).rstrip("/") + "/platform"
    payload = {
        "action": "my_works",
        "platform": spec.key,
        "login_cookie_names": list(spec.login_cookie_names),
    }
    try:
        result = _post_bridge(endpoint=endpoint, token=bridge_token, payload=payload)
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            error_payload = {"error": str(exc)}
        if exc.code in {401, 502, 503, 504}:
            return {
                "ok": False,
                "unavailable": True,
                "error": f"本机通道不可用（HTTP {exc.code}）：{error_payload.get('error', '')}",
            }
        return {"ok": False, "error": error_payload.get("error", str(exc))}
    except Exception as exc:  # noqa: BLE001
        logger.info("调用本机 /platform 失败（按通道不可用处理）: %s", exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}

    if not result.get("ok"):
        error = str(result.get("error") or "抓取失败")
        if error.startswith("login_required"):
            return {
                "ok": False,
                "platform": spec.key,
                "login_required": True,
                "error": f"{spec.name} 尚未登录（或登录已失效）：请在桌面客户端打开「平台登录」扫码后重试",
            }
        if error.startswith("unsupported_platform"):
            return {"ok": False, "error": f"{spec.name} 的「我的作品」抓取尚未支持"}
        return {"ok": False, "error": error, "attempts": result.get("attempts") or []}

    parsed = parse_works_payload(result)
    links = [item["url"] for item in parsed["works"]]
    return {
        "ok": True,
        "platform": spec.key,
        "platform_name": spec.name,
        **parsed,
        "links": links,
        "hint": (
            "把上面这些链接交给 video_style_learn（links 参数，逗号分隔）即可下载入库并产出风格画像，"
            "之后按画像剪片。"
        ),
    }


def fetch_platform_note_video(
    *, account_id: Any, url: str, platform: str = "xhs"
) -> dict[str, Any]:
    """把单条笔记/视频链接解析为可下载的视频直链（桌面端带登录态执行）。

    与 ``fetch_platform_works`` 同一通道（``/platform`` bridge），只是 action 换成
    ``note_video``：用户给一条对标笔记链接时，不需要先进入「我的作品」列表。

    Returns:
        ``{ok, video_url, title, source_url, page_text}``；失败时
        ``unavailable=True``（桌面通道不可用）或 ``error=video_not_found``。
    """
    spec = get_platform_spec(platform)
    normalized = str(url or "").strip()
    if not normalized:
        return {"ok": False, "error": "链接不能为空"}
    resolved = resolve_desktop_bridge(account_id, purpose="/platform")
    if not resolved:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备：解析笔记需要在你自己的电脑上带登录态打开平台页面"
            "（请打开桌面客户端后重试）",
        }
    bridge_url, bridge_token = resolved
    endpoint = str(bridge_url).rstrip("/") + "/platform"
    payload = {"action": "note_video", "platform": spec.key, "url": normalized}
    try:
        result = _post_bridge(endpoint=endpoint, token=bridge_token, payload=payload)
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            error_payload = {"error": str(exc)}
        if exc.code in {401, 502, 503, 504}:
            return {
                "ok": False,
                "unavailable": True,
                "error": f"本机通道不可用（HTTP {exc.code}）：{error_payload.get('error', '')}",
            }
        return {"ok": False, "error": error_payload.get("error", str(exc))}
    except Exception as exc:  # noqa: BLE001
        logger.info("调用本机 /platform（note_video）失败: %s", exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}
    if not isinstance(result, dict):
        return {"ok": False, "error": "解析返回格式异常"}
    return result
