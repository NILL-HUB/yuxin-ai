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

__all__ = [
    "resolve_local_kb_root",
    "read_local_kb_file",
    "stat_local_kb_file",
    "delete_local_kb_file",
]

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


def _call_local_file(payload: dict[str, Any], *, account_id: Any, device_id: str = "", timeout: int) -> dict[str, Any]:
    """调用设备侧 `/localfile`：优先直连 bridge，失败回退设备网关。

    两条通道的必要性（2026-12-05）：
    - **桌面端**：本机开着 HTTP bridge（127.0.0.1:9876），服务端能直连；
    - **手机 App**（Capacitor）：**没有**本地 HTTP 服务，云端不可能直连手机。
      手机只能在开机时主动外连 Socket.IO `/device` 命名空间，服务端经网关下发，
      设备执行后经 HTTP 回传结果（上行无 NAT 问题）。

    因此这里按「先直连、再网关」顺序解析：桌面端命中第一条即返回（少一跳），
    手机上第一条必然解析不到，自动落第二条。两条通道返回同构 JSON，
    上层（流式读取、读取根目录等）无需感知差异。
    """
    endpoint = _resolve_endpoint(account_id, device_id=device_id)
    if endpoint is not None:
        url, token = endpoint
        return _post_local_file(endpoint=url, token=token, payload=payload, timeout=timeout)

    # 回退：设备网关（手机 App / 无法直连的设备）
    gateway_device_id = str(device_id or "").strip()
    if not gateway_device_id:
        # 没有 device_id 时既无法直连也无法下发：按「设备不可用」处理（带 unavailable），
        # 而不是「参数错误」——调用方靠这个标记决定是否提示「打开客户端」
        return {
            "ok": False,
            "unavailable": True,
            "error": (
                "未找到可用的设备：该文件在你的电脑或手机上，"
                "请打开桌面客户端 / 手机 App 后重试"
            ),
        }
    try:
        from app.http.module import injector
        from internal.service.device_gateway_service import DeviceGatewayService

        result = injector.get(DeviceGatewayService).call_device(
            gateway_device_id,
            purpose="/localfile",
            payload=payload,
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("经设备网关调用 /localfile 失败 device=%s: %s", gateway_device_id, exc)
        return {"ok": False, "unavailable": True, "error": f"设备网关调用失败：{exc}"}

    if result is None:
        return {
            "ok": False,
            "unavailable": True,
            "error": "该设备当前不在线：请打开手机 App 或桌面客户端后重试",
        }
    return result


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
    custom_root = str(explicit_root or "").strip()
    if custom_root:
        # 自定义根：不调 op=root（那是默认目录）；设备可达性由后续实际读写校验
        return {"ok": True, "root": custom_root, "device_id": str(device_id or "").strip()}
    try:
        # 统一走「直连 bridge → 设备网关回退」：手机 App 没有本地 HTTP 服务，
        # 只能经网关下发（2026-12-05）
        result = _call_local_file(
            {"op": "root"},
            account_id=account_id,
            device_id=device_id,
            timeout=_DELETE_TIMEOUT_SEC,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("取本地库根目录失败: %s", exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}
    if not result.get("ok"):
        failure = {"ok": False, "error": result.get("error") or "取本地库根目录失败"}
        if result.get("unavailable"):
            failure["unavailable"] = True
        return failure
    return {"ok": True, "root": str(result.get("root") or ""), "device_id": str(result.get("device_id") or "")}


def stat_local_kb_file(
    *, account_id: Any, path: str, device_id: str = "", root: str = ""
) -> dict[str, Any]:
    """校验本机文件是否存在并返回大小（桌面端本机导入登记前使用）。"""
    target = str(path or "").strip()
    if not target:
        return {"ok": False, "error": "缺少本机路径"}
    try:
        result = _call_local_file(
            {
                "op": "stat",
                "path": target,
                **({"root": root.strip()} if str(root or "").strip() else {}),
            },
            account_id=account_id,
            device_id=device_id,
            timeout=_DELETE_TIMEOUT_SEC,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("读取本地文件状态失败 path=%s: %s", target, exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}
    if not result.get("ok"):
        failure = {"ok": False, "error": result.get("error") or "读取本机文件状态失败"}
        if result.get("unavailable"):
            failure["unavailable"] = True
        return failure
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
    try:
        result = _call_local_file(
            {"op": "read", "path": target, **({"root": root.strip()} if str(root or "").strip() else {})},
            account_id=account_id,
            device_id=device_id,
            timeout=_READ_TIMEOUT_SEC,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("读取本地库文件失败 path=%s: %s", target, exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}
    if not result.get("ok"):
        failure = {"ok": False, "error": result.get("error") or "读取本地库文件失败"}
        if result.get("unavailable"):
            failure["unavailable"] = True
        return failure
    size = int(result.get("size_bytes") or 0)
    if size > _MAX_READ_BYTES:
        return {"ok": False, "error": f"文件过大（{size} 字节），拒绝一次性拉取"}
    try:
        content = base64.b64decode(result.get("content_base64") or "")
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "本机返回的内容解码失败"}
    return {"ok": True, "content": content, "size_bytes": len(content), "path": target}


def stream_local_attachment_to_file(
    *,
    account_id: Any,
    path: str,
    target_file: str,
    session_id: str = "",
    device_id: str = "",
    chunk_size: int = 8 * 1024 * 1024,
) -> dict[str, Any]:
    """把本机附件**分段**拉到服务端临时文件（GB 级不爆内存）。

    为什么不用一次性读取：那条路径把整个文件 base64 后
    放在一个 JSON 响应里，几 G 的文件会同时打爆两端内存。分段读的峰值内存
    只与 `chunk_size` 有关，写入仍然是流式追加。

    只用于解析前的一次性落地；解析完由调用方删除临时文件。
    """
    target = str(path or "").strip()
    if not target:
        return {"ok": False, "error": "缺少本机路径"}

    scope_root = ""
    try:
        import os as _os

        scope_root = _os.path.dirname(target)
    except Exception:  # noqa: BLE001
        scope_root = ""
    if scope_root and str(session_id or "").strip():
        try:
            from app.http.module import injector
            from internal.service.session_scope_service import SessionScopeService

            injector.get(SessionScopeService).grant(
                account_id=account_id,
                session_id=str(session_id),
                scope_root=scope_root,
                granted_via="attachment_picker",
            )
        except Exception:  # noqa: BLE001
            logger.warning("登记附件会话授权失败 path=%s", target[:120], exc_info=True)

    written = 0
    offset = 0
    try:
        with open(target_file, "wb") as handle:
            while True:
                # 分段读同样支持网关通道（手机 App 没有本地 HTTP 服务）
                result = _call_local_file(
                    {
                        "op": "read_chunk",
                        "path": target,
                        "offset": offset,
                        "length": chunk_size,
                        **({"root": scope_root} if scope_root else {}),
                    },
                    account_id=account_id,
                    device_id=device_id,
                    timeout=_READ_TIMEOUT_SEC,
                )
                if not result.get("ok"):
                    failure = {"ok": False, "error": result.get("error") or "分段读取失败"}
                    if result.get("unavailable"):
                        failure["unavailable"] = True
                    return failure
                chunk = base64.b64decode(result.get("content_base64") or "")
                if chunk:
                    handle.write(chunk)
                    written += len(chunk)
                offset += len(chunk)
                if result.get("eof") or not chunk:
                    break
    except Exception as exc:  # noqa: BLE001
        logger.info("分段读取本机附件失败 path=%s: %s", target, exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}

    return {"ok": True, "size_bytes": written, "path": target}


def delete_local_kb_file(
    *, account_id: Any, path: str, device_id: str = "", root: str = ""
) -> dict[str, Any]:
    """删除本地库文件（移入**本机回收站**，用户可恢复）。"""
    target = str(path or "").strip()
    if not target:
        return {"ok": False, "error": "缺少本机路径"}
    try:
        result = _call_local_file(
            {"op": "delete", "path": target, **({"root": root.strip()} if str(root or "").strip() else {})},
            account_id=account_id,
            device_id=device_id,
            timeout=_DELETE_TIMEOUT_SEC,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("删除本地库文件失败 path=%s: %s", target, exc)
        return {"ok": False, "unavailable": True, "error": f"无法连接本机服务：{exc}"}
    if not result.get("ok"):
        failure = {"ok": False, "error": result.get("error") or "删除本机文件失败"}
        if result.get("unavailable"):
            failure["unavailable"] = True
        return failure
    return {"ok": True, "removed": bool(result.get("removed"))}
