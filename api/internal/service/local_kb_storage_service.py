"""本地知识库（storage_location=local）的设备侧通道。

**职责**：本地库的文件只存在于用户电脑上，服务端需要：
1. **取根目录**（`op=root`）：产物要落到稳定目录（渲染 worker 的临时工作目录 24h 后被清扫，
   登记它等于让文件一天后消失）；服务端据此把 `persist_dir` 传给渲染 worker。
2. **按需读取字节**（`op=read`）：解析（ASR/视觉）需要字节时临时拉取；用完即弃
   （派生文本/帧留在云端，原文件不上云）。
3. **删除**（`op=delete`）：移入本机回收站（用户可恢复），与 os 工具同语义。

通道：`resolve_desktop_bridge` → bridge `/localfile`（Electron 主进程进程内处理，
只允许用户「文档/钰见我本地素材」根目录内的路径）。
"""

from __future__ import annotations

import base64
import json
import logging
import urllib.error
import urllib.request
from typing import Any

from internal.service.desktop_bridge_resolver import resolve_desktop_bridge

logger = logging.getLogger(__name__)

__all__ = ["resolve_local_kb_root", "read_local_kb_file", "stat_local_kb_file", "delete_local_kb_file"]

# 读取字节是「本机 → 服务端」的一次性传输（仅解析时），给足超时；上限防误拉超大文件
_READ_TIMEOUT_SEC = 600
_DELETE_TIMEOUT_SEC = 120
_MAX_READ_BYTES = 2 * 1024 * 1024 * 1024  # 2GB（本地库可能是长视频成片）


def _post_local_file(*, endpoint: str, token: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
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
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8", errors="replace")
        return json.loads(raw or "{}")


def _resolve_endpoint(account_id: Any, *, device_id: str = "") -> tuple[str, str] | None:
    resolved = resolve_desktop_bridge(
        account_id, purpose="/localfile", device_id=(device_id or None)
    )
    if not resolved:
        return None
    bridge_url, bridge_token = resolved
    return str(bridge_url).rstrip("/") + "/localfile", bridge_token


def resolve_local_kb_root(
    *, account_id: Any, device_id: str = "", explicit_root: str = ""
) -> dict[str, Any]:
    """取该设备上的本地库根目录（不存在时由桌面端创建）。

    ``explicit_root``：该知识库的**自定义存储目录**（`knowledge_base.local_root`，
    2026-10-17 用户设计：建本机库时可选）——非空时直接返回它（仍要求设备在线，
    因为后续读写要经 bridge）；空时返回并创建桌面端默认根。

    Returns:
        `{ok, root, device_id}` 或 `{ok: False, unavailable|error}`。
    """
    resolved = _resolve_endpoint(account_id, device_id=device_id)
    if resolved is None:
        return {
            "ok": False,
            "unavailable": True,
            "error": (
                "未找到可用的桌面设备：本地知识库的文件保存在你自己的电脑上，"
                "请打开桌面客户端后重试"
            ),
        }
    endpoint, token = resolved
    custom_root = str(explicit_root or "").strip()
    if custom_root:
        # 自定义根：不调 op=root（那是默认目录）；设备可达性已由 _resolve_endpoint 校验
        return {"ok": True, "root": custom_root, "device_id": str(device_id or "").strip()}
    try:
        result = _post_local_file(
            endpoint=endpoint, token=token, payload={"op": "root"}, timeout=_DELETE_TIMEOUT_SEC
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("取本地库根目录失败: %s", exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "取本地库根目录失败"}
    return {"ok": True, "root": str(result.get("root") or ""), "device_id": str(result.get("device_id") or "")}


def stat_local_kb_file(
    *, account_id: Any, path: str, device_id: str = "", root: str = ""
) -> dict[str, Any]:
    """校验本机文件是否存在并返回大小（桌面端本机导入登记前使用）。"""
    target = str(path or "").strip()
    if not target:
        return {"ok": False, "error": "缺少本机路径"}
    resolved = _resolve_endpoint(account_id, device_id=device_id)
    if resolved is None:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备：该文件在你的电脑上，请打开桌面客户端后重试",
        }
    endpoint, token = resolved
    try:
        result = _post_local_file(
            endpoint=endpoint,
            token=token,
            payload={
                "op": "stat",
                "path": target,
                **({"root": root.strip()} if str(root or "").strip() else {}),
            },
            timeout=_DELETE_TIMEOUT_SEC,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("读取本地文件状态失败 path=%s: %s", target, exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "读取本机文件状态失败"}
    return {
        "ok": True,
        "exists": bool(result.get("exists")),
        "size": int(result.get("size") or 0),
        "mtime": result.get("mtime") or 0,
        "is_dir": bool(result.get("is_dir")),
    }


def read_local_kb_file(
    *, account_id: Any, path: str, device_id: str = "", root: str = ""
) -> dict[str, Any]:
    """按需读取本地库文件字节（仅解析/预览等临时用途；原文件不上云）。"""
    target = str(path or "").strip()
    if not target:
        return {"ok": False, "error": "缺少本机路径"}
    resolved = _resolve_endpoint(account_id, device_id=device_id)
    if resolved is None:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备：该文件在你的电脑上，请打开桌面客户端后重试",
        }
    endpoint, token = resolved
    try:
        result = _post_local_file(
            endpoint=endpoint,
            token=token,
            payload={"op": "read", "path": target, **({"root": root.strip()} if str(root or "").strip() else {})},
            timeout=_READ_TIMEOUT_SEC,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("读取本地库文件失败 path=%s: %s", target, exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "读取本地库文件失败"}
    size = int(result.get("size_bytes") or 0)
    if size > _MAX_READ_BYTES:
        return {"ok": False, "error": f"文件过大（{size} 字节），拒绝一次性拉取"}
    try:
        content = base64.b64decode(result.get("content_base64") or "")
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "本机返回的内容解码失败"}
    return {"ok": True, "content": content, "size_bytes": len(content), "path": target}


def delete_local_kb_file(
    *, account_id: Any, path: str, device_id: str = "", root: str = ""
) -> dict[str, Any]:
    """删除本地库文件（移入**本机回收站**，用户可恢复）。"""
    target = str(path or "").strip()
    if not target:
        return {"ok": False, "error": "缺少本机路径"}
    resolved = _resolve_endpoint(account_id, device_id=device_id)
    if resolved is None:
        return {"ok": False, "unavailable": True, "error": "未找到可用的桌面设备，无法删除本机文件"}
    endpoint, token = resolved
    try:
        result = _post_local_file(
            endpoint=endpoint,
            token=token,
            payload={"op": "delete", "path": target, **({"root": root.strip()} if str(root or "").strip() else {})},
            timeout=_DELETE_TIMEOUT_SEC,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("删除本地库文件失败 path=%s: %s", target, exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "删除本机文件失败"}
    return {"ok": True, "removed": bool(result.get("removed"))}
