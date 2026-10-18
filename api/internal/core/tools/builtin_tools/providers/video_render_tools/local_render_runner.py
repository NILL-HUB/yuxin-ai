"""在用户本机执行渲染（经桌面 bridge）。

服务端不直接跑 Node/Chromium，而是把脚本下发到用户设备上的 render worker
（`scripts/render_worker.py`），由用户机器的 CPU 出片——把重负载算力外部化。

通道解析**必须**走 `resolve_desktop_bridge`（按账号动态解析已注册设备），
不可只读静态 env：桌面端 token 每次启动随机生成，静态配置对不上（`browser_action`
曾有此断链，已于 2026-09-25 修复并同样改走 `resolve_desktop_bridge`）。

语义区分（决定是否回退云端）：
- `unavailable=True` —— 通道本身不可用（无注册设备 / 连不上 bridge）。
  上层可据此回退云端渲染。
- `ok=False` 且无 `unavailable` —— 通道可用但渲染失败（环境缺二进制、
  脚本非法等）。属业务失败，**不回退**，直接报错给用户。
"""
from __future__ import annotations

import base64
import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

from internal.service.desktop_bridge_resolver import resolve_desktop_bridge

logger = logging.getLogger(__name__)

__all__ = [
    "render_on_local_device",
    "finish_on_local_device",
    "clean_on_local_device",
    "style_probe_on_local_device",
    "burn_subtitles_on_local_device",
    "fetch_local_artifact",
]

# 渲染是分钟级长任务，超时必须显著大于服务端 CLI 超时（RENDER_TIMEOUT_SEC，默认 1800s）
_LOCAL_RENDER_TIMEOUT_SEC = 1900

_ARTIFACT_TIMEOUT_SEC = 300


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _post_render(*, endpoint: str, token: str, payload: dict) -> dict:
    """POST 到本机 render worker，返回解析后的 JSON。"""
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
    with urllib.request.urlopen(request, timeout=_LOCAL_RENDER_TIMEOUT_SEC) as response:
        raw = response.read().decode("utf-8", errors="replace")
        return json.loads(raw or "{}")


def render_on_local_device(
    *, composition: dict, account_id: Any, name: str = ""
) -> dict[str, Any]:
    """在用户本机渲染；返回 {ok, path, size_bytes, name} 或错误。

    失败时若为「通道不可用」，额外带 `unavailable=True` 供上层决定是否回退云端。
    """
    resolved = resolve_desktop_bridge(account_id, purpose="/render")
    if not resolved:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备（当前账号未注册在线设备），且未配置静态桌面桥",
        }

    bridge_url, bridge_token = resolved
    endpoint = _normalize_text(bridge_url).rstrip("/") + "/render"
    payload = {"composition": composition, "name": _normalize_text(name)}

    try:
        result = _post_render(endpoint=endpoint, token=bridge_token, payload=payload)
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            error_payload = {"error": str(exc)}
        # 401/502 属通道问题（bridge 鉴权失败 / worker 不在），可回退
        if exc.code in {401, 502, 503, 504}:
            return {
                "ok": False,
                "unavailable": True,
                "error": f"本机渲染通道不可用（HTTP {exc.code}）：{error_payload.get('error', '')}",
            }
        return {"ok": False, "error": error_payload.get("error", str(exc))}
    except Exception as exc:  # noqa: BLE001 - 网络层失败统一按通道不可用处理
        logger.info("调用本机渲染 worker 失败（按通道不可用处理）: %s", exc)
        return {
            "ok": False,
            "unavailable": True,
            "error": f"无法连接本机渲染服务：{exc}",
        }

    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "本机渲染失败"}

    return {
        "ok": True,
        "path": result.get("path", ""),
        "size_bytes": int(result.get("size_bytes") or 0),
        "name": result.get("name") or name or "渲染成品",
    }


def _post_artifact(*, endpoint: str, token: str, payload: dict) -> dict:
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
    with urllib.request.urlopen(request, timeout=_ARTIFACT_TIMEOUT_SEC) as response:
        raw = response.read().decode("utf-8", errors="replace")
        return json.loads(raw or "{}")


def clean_on_local_device(
    *, clean_payload: dict, account_id: Any, name: str = "", persist_dir: str = ""
) -> dict[str, Any]:
    """素材加工（去水印/提清晰度/抽音频）**在用户本机执行**（与渲染/精修同通道）。

    与成片精修同理：放大与去水印都要重编码整条素材，属重任务，一律外部化到用户设备。

    负载形状（服务端组装）::

        {"job": "clean",
         "clean": {"source": <素材直链>, "ops": <normalize_clean_ops 输入>,
                   "extract_audio": bool, "name": <成品名>},
         "name": <成品名>}

    返回 ``{ok, path, size_bytes, name, audio_path?, audio_size_bytes?, audio_name?}``；
    通道不可用时带 ``unavailable=True``。
    """
    resolved = resolve_desktop_bridge(account_id, purpose="/render")
    if not resolved:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备（请启动桌面客户端后重试）",
        }

    bridge_url, bridge_token = resolved
    endpoint = _normalize_text(bridge_url).rstrip("/") + "/render"
    payload = {"job": "clean", "clean": clean_payload, "name": _normalize_text(name)}
    # 本地知识库：产物落到设备上的稳定目录（工作目录会被清扫，不能长期登记）
    if str(persist_dir or "").strip():
        payload["persist_dir"] = str(persist_dir).strip()

    try:
        result = _post_render(endpoint=endpoint, token=bridge_token, payload=payload)
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            error_payload = {"error": str(exc)}
        if exc.code in {401, 502, 503, 504}:
            return {
                "ok": False,
                "unavailable": True,
                "error": f"本机执行通道不可用（HTTP {exc.code}）：{error_payload.get('error', '')}",
            }
        return {"ok": False, "error": error_payload.get("error", str(exc))}
    except Exception as exc:  # noqa: BLE001
        logger.info("调用本机 worker 失败（按通道不可用处理）: %s", exc)
        return {
            "ok": False,
            "unavailable": True,
            "error": f"无法连接本机渲染服务：{exc}",
        }

    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "本机素材加工失败"}

    return {
        "ok": True,
        "path": result.get("path", ""),
        "size_bytes": int(result.get("size_bytes") or 0),
        "name": result.get("name") or name or "素材加工",
        "audio_path": result.get("audio_path", ""),
        "audio_size_bytes": int(result.get("audio_size_bytes") or 0),
        "audio_name": result.get("audio_name") or "",
        "audio_error": result.get("audio_error", ""),
    }


def style_probe_on_local_device(
    *, style_payload: dict, account_id: Any
) -> dict[str, Any]:
    """风格探测**在用户本机执行**（切点检测要完整解码整条参考视频，属重任务）。

    负载形状::

        {"job": "style_probe",
         "style": {"source": <参考视频直链>, "scene_threshold": 0.25, "frames": 3}}

    返回 ``{ok, metrics, frames}``（帧为 base64，随响应回传，无大文件）；通道不可用时带
    ``unavailable=True``。
    """
    resolved = resolve_desktop_bridge(account_id, purpose="/render")
    if not resolved:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备（请启动桌面客户端后重试）",
        }

    bridge_url, bridge_token = resolved
    endpoint = _normalize_text(bridge_url).rstrip("/") + "/render"
    payload = {"job": "style_probe", "style": style_payload}

    try:
        result = _post_render(endpoint=endpoint, token=bridge_token, payload=payload)
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            error_payload = {"error": str(exc)}
        if exc.code in {401, 502, 503, 504}:
            return {
                "ok": False,
                "unavailable": True,
                "error": f"本机执行通道不可用（HTTP {exc.code}）：{error_payload.get('error', '')}",
            }
        return {"ok": False, "error": error_payload.get("error", str(exc))}
    except Exception as exc:  # noqa: BLE001
        logger.info("调用本机 worker 失败（按通道不可用处理）: %s", exc)
        return {
            "ok": False,
            "unavailable": True,
            "error": f"无法连接本机渲染服务：{exc}",
        }

    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "本机风格探测失败"}

    return {
        "ok": True,
        "metrics": result.get("metrics") or {},
        "frames": result.get("frames") or [],
    }


def burn_subtitles_on_local_device(
    *, subtitle_payload: dict, account_id: Any, name: str = ""
) -> dict[str, Any]:
    """字幕烧录**在用户本机执行**（烧录必须重编码整条视频，属重任务）。

    负载形状::

        {"job": "subtitle",
         "subtitle": {"source": <素材直链>, "srt": <SRT 文本>, "name": <成品名>},
         "name": <成品名>}

    本机侧还会做**字体可用性自检**（libass 找不到字体时静默不渲染、退出码仍为 0——
    仓库内既有实测缺陷），不可见即返回可读错误。
    """
    resolved = resolve_desktop_bridge(account_id, purpose="/render")
    if not resolved:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备（请启动桌面客户端后重试）",
        }

    bridge_url, bridge_token = resolved
    endpoint = _normalize_text(bridge_url).rstrip("/") + "/render"
    payload = {"job": "subtitle", "subtitle": subtitle_payload, "name": _normalize_text(name)}

    try:
        result = _post_render(endpoint=endpoint, token=bridge_token, payload=payload)
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            error_payload = {"error": str(exc)}
        if exc.code in {401, 502, 503, 504}:
            return {
                "ok": False,
                "unavailable": True,
                "error": f"本机执行通道不可用（HTTP {exc.code}）：{error_payload.get('error', '')}",
            }
        return {"ok": False, "error": error_payload.get("error", str(exc))}
    except Exception as exc:  # noqa: BLE001
        logger.info("调用本机 worker 失败（按通道不可用处理）: %s", exc)
        return {
            "ok": False,
            "unavailable": True,
            "error": f"无法连接本机渲染服务：{exc}",
        }

    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "本机字幕烧录失败"}

    return {
        "ok": True,
        "path": result.get("path", ""),
        "size_bytes": int(result.get("size_bytes") or 0),
        "name": result.get("name") or name or "字幕视频",
    }


def fetch_local_artifact(
    *, account_id: Any, artifact_path: str, cleanup: bool = True
) -> dict[str, Any]:
    """取回本机渲染产物字节（经 bridge `/artifact` 路由）。

    约定：bridge 侧实现 `/artifact` → render worker 的 `POST /artifact`，
    入参 {"path": ..., "cleanup": bool}，返回 {"ok": True, "name": ..., "content_base64": ...}。

    `cleanup=False` 用于**多产物作业**：先取视频时保留工作目录，等音频取走后再清理
    （否则先取的产物会把同目录的其它产物一起删掉）。
    """
    resolved = resolve_desktop_bridge(account_id, purpose="/artifact")
    if not resolved:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备，无法取回本机渲染产物",
        }

    bridge_url, bridge_token = resolved
    endpoint = _normalize_text(bridge_url).rstrip("/") + "/artifact"
    try:
        result = _post_artifact(
            endpoint=endpoint,
            token=bridge_token,
            payload={"path": _normalize_text(artifact_path), "cleanup": bool(cleanup)},
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "unavailable": True,
            "error": f"取回本机渲染产物失败：{exc}",
        }

    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "取回产物失败"}
    try:
        content = base64.b64decode(result.get("content_base64") or "")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"产物解码失败：{exc}"}
    return {
        "ok": True,
        "name": result.get("name") or "render-output.mp4",
        "content": content,
    }


def finish_on_local_device(
    *, finish_payload: dict, account_id: Any, name: str = "", persist_dir: str = ""
) -> dict[str, Any]:
    """成片精修**在用户本机执行**（经桌面 bridge，与渲染同通道）。

    为什么必须走本机：精修是重任务（多路素材解码 + 两次编码 + 防抖），设计上把重
    算力外部化到用户设备（云端常驻只做轻量内容）。实测把 5 路 1440×2560 的 filter
    graph 塞进 5.8G 宿主服务端会被 SIGKILL——本机执行是架构要求，不是优化项。

    负载形状（服务端组装）::

        {"job": "finish",
         "finish": {"plan": <normalize_plan 输出>, "clips": [<素材 URL>...],
                    "bgm": <音频/视频 URL 或空>, "ass": <ASS 字幕文本或空>},
         "name": <成品名>}

    返回 ``{ok, path, size_bytes, name}``；通道不可用时带 ``unavailable=True``。
    """
    resolved = resolve_desktop_bridge(account_id, purpose="/render")
    if not resolved:
        return {
            "ok": False,
            "unavailable": True,
            "error": "未找到可用的桌面设备（请启动桌面客户端后重试）",
        }

    bridge_url, bridge_token = resolved
    endpoint = _normalize_text(bridge_url).rstrip("/") + "/render"
    payload = {
        "job": "finish",
        "finish": finish_payload,
        "name": _normalize_text(name),
    }
    # 本地知识库：要求产物落到设备上的稳定目录（worker 工作目录会被清扫，不能长期登记）
    if str(persist_dir or "").strip():
        payload["persist_dir"] = str(persist_dir).strip()

    try:
        result = _post_render(endpoint=endpoint, token=bridge_token, payload=payload)
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            error_payload = {"error": str(exc)}
        if exc.code in {401, 502, 503, 504}:
            return {
                "ok": False,
                "unavailable": True,
                "error": f"本机执行通道不可用（HTTP {exc.code}）：{error_payload.get('error', '')}",
            }
        return {"ok": False, "error": error_payload.get("error", str(exc))}
    except Exception as exc:  # noqa: BLE001 - 网络层失败统一按通道不可用处理
        logger.info("调用本机 worker 失败（按通道不可用处理）: %s", exc)
        return {
            "ok": False,
            "unavailable": True,
            "error": f"无法连接本机渲染服务：{exc}",
        }

    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "本机成片精修失败"}

    return {
        "ok": True,
        "path": result.get("path", ""),
        "size_bytes": int(result.get("size_bytes") or 0),
        "name": result.get("name") or name or "成片",
        # 搬运到本地库目录失败时如实回报（调用方据此提示，不假成功）
        "persist_error": str(result.get("persist_error") or ""),
        # 成片元信息（worker 侧 ffprobe 探测）：必须逐层透传——Agent 的「时长/分辨率
        # 硬约束」自检就靠它；白名单式重建返回体会在这里静默丢字段
        "duration_sec": float(result.get("duration_sec") or 0.0),
        "width": int(result.get("width") or 0),
        "height": int(result.get("height") or 0),
    }
