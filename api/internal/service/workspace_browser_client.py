"""会员工作区浏览器通道（单一权威，2026-12-11）。

## 背景

`browser_action` 与工作台（`BrowserSessionService`）都需要在工作区模式下
访问容器内浏览器桥（`127.0.0.1:9222`，经 agent-host daemon 的 `exec` 通道）。
此前这套「会员校验 + 开关 + 冷却 + base64 + curl」只写在 `browser_action` 里，
工作台没有分支 → 工作区模式下工作台画面与 agent 实际执行面不一致。

本模块把「能不能用工作区 + 怎么调 + 失败冷却」收敛为唯一实现；调用方只
消费结果，禁止再复制一份 exec 命令（仓库「禁止平行机制」）。

## 降级语义

容器里没起桥（旧镜像 / 内存不足 / curl 失败）时返回 `None`，由调用方回退
P0 云端通道；失败账号冷却 5 分钟，避免每个动作都先失败一次。
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

WORKSPACE_BROWSER_PORT = 9222
WORKSPACE_BROWSER_COOLDOWN_SECONDS = 300
_EXEC_TIMEOUT_SECONDS = 120
_CURL_MAX_SECONDS = 90

#: account_id -> 冷却截止时间（monotonic）
_down: dict[str, float] = {}
#: account_id -> (解析时间, service)；工作台每 2s 轮询，不能每次都查 DB/探活
_target_cache: dict[str, tuple[float, Any]] = {}
_TARGET_TTL_SECONDS = 5.0
_lock = threading.Lock()


def _account_key(account_id: Any) -> str:
    return str(account_id or "").strip()


def ready(account_id: Any) -> bool:
    """账号是否不在冷却期（只判冷却，不判会员/开关）。"""
    key = _account_key(account_id)
    if not key:
        return False
    with _lock:
        until = _down.get(key) or 0.0
    return time.monotonic() >= until


def mark_down(account_id: Any, reason: str) -> None:
    key = _account_key(account_id)
    if not key:
        return
    with _lock:
        _down[key] = time.monotonic() + WORKSPACE_BROWSER_COOLDOWN_SECONDS
        _target_cache.pop(key, None)
    logger.warning(
        "工作区浏览器不可用，%ss 内回退云端浏览器 account=%s: %s",
        WORKSPACE_BROWSER_COOLDOWN_SECONDS,
        key[:8],
        reason,
    )


def reset(account_id: Any) -> None:
    """清冷却与解析缓存（测试/管理员排障用）。"""
    key = _account_key(account_id)
    if key:
        with _lock:
            _down.pop(key, None)
            _target_cache.pop(key, None)


def resolve_target(account_id: Any) -> Any | None:
    """返回可用的 `AgentWorkspaceService`；未启用/非会员/冷却中返回 None。

    会员校验仍由 `AgentWorkspaceService` 负责（单一权威），这里只判
    「能力是否可用」，避免两处口径分叉。
    """
    key = _account_key(account_id)
    if not key or not ready(key):
        return None
    with _lock:
        cached = _target_cache.get(key)
        if cached is not None and time.monotonic() - cached[0] < _TARGET_TTL_SECONDS:
            return cached[1]
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        cfg = GlobalControlConfigService.get_agent_workspace()
        if not cfg.get("enabled") or not cfg.get("browser_in_workspace", True):
            return None
    except Exception:
        return None
    try:
        from internal.service.agent_workspace_service import AgentWorkspaceService

        service = AgentWorkspaceService()
        status = service.status(key)
    except Exception:
        return None
    if not status.get("has_workspace") or status.get("status") not in {
        "running",
        "stopped",
    }:
        return None
    with _lock:
        _target_cache[key] = (time.monotonic(), service)
    return service


def build_bridge_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """把工具/工作台 payload 映射成容器内桥的请求体。

    `session_id` 必须透传：桥按它分页面；丢了就会退化成账号级单页面
    （2026-12-11 修）。
    """
    return {
        "action": str(payload.get("action") or "navigate").strip().lower(),
        "session_id": str(
            payload.get("session_id") or payload.get("session_key") or ""
        ).strip(),
        "url": str(payload.get("url") or ""),
        "selector": str(payload.get("selector") or ""),
        "text": str(payload.get("text") or ""),
        "key": str(payload.get("key") or ""),
        "x": payload.get("x"),
        "y": payload.get("y"),
        "timeout_ms": min(int(payload.get("timeout") or 30000), 60000),
        "seconds": max(
            0.0, min(int(payload.get("wait_ms") or 0) / 1000.0, 30.0)
        )
        or 1.0,
        "path": str(payload.get("path") or ""),
        "read_only": payload.get("read_only"),
        "allowed_origins": payload.get("allowed_origins"),
    }


def _exec_bridge(
    service: Any, account_id: str, bridge_payload: dict[str, Any]
) -> dict[str, Any] | None:
    encoded = base64.b64encode(
        json.dumps(bridge_payload, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    # 经 daemon 的 exec 通道访问容器内 127.0.0.1，不需要端口映射。
    # base64 传输避开 JSON 里引号与 shell 的相互转义。
    command = (
        f"printf %s '{encoded}' | base64 -d | "
        f"curl -s -m {_CURL_MAX_SECONDS} -X POST "
        f"http://127.0.0.1:{WORKSPACE_BROWSER_PORT}/act "
        "-H 'Content-Type: application/json' --data-binary @-"
    )
    try:
        result = service.exec(
            account_id,
            command=command,
            timeout_seconds=_EXEC_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - 任何失败都降级，不打断用户
        mark_down(account_id, f"exec 失败：{exc}")
        return None
    if result.get("exit_code") != 0 or not str(result.get("stdout") or "").strip():
        mark_down(
            account_id,
            f"桥无响应 exit={result.get('exit_code')} "
            f"err={str(result.get('stderr') or '')[:120]}",
        )
        return None
    try:
        data = json.loads(str(result.get("stdout") or ""))
    except Exception:
        mark_down(account_id, "桥返回非 JSON（镜像未更新？）")
        return None
    if not isinstance(data, dict):
        mark_down(account_id, "桥返回非对象")
        return None
    if data.get("ok") is False and "Connection refused" in str(data.get("error") or ""):
        mark_down(account_id, "容器内浏览器桥未启动")
        return None
    data["workspace"] = True
    return data


def call_with_service(
    service: Any, account_id: Any, payload: dict[str, Any]
) -> dict[str, Any] | None:
    """用已解析的 service 调一次桥；失败返回 None（调用方回退 P0）。"""
    key = _account_key(account_id)
    if service is None or not key:
        return None
    return _exec_bridge(service, key, build_bridge_payload(payload))


def call(
    account_id: Any, payload: dict[str, Any]
) -> dict[str, Any] | None:
    """解析工作区并调一次桥；不可用返回 None。"""
    service = resolve_target(account_id)
    if service is None:
        return None
    return call_with_service(service, account_id, payload)


def cancel(account_id: Any, session_key: str) -> None:
    """用户停止：向容器内桥发 cancel（只关当前会话页），尽力而为。

    与动作调用分开：cancel 走独立 exec，不能被正在阻塞的动作请求挡住。
    """
    key = _account_key(account_id)
    session_key = str(session_key or "").strip()
    if not key or not session_key:
        return
    service = resolve_target(key)
    if service is None:
        return
    try:
        _exec_bridge(
            service,
            key,
            {"action": "cancel", "session_id": session_key},
        )
    except Exception:  # noqa: BLE001 - 停止是尽力而为
        logger.warning(
            "停止工作区浏览器会话失败 account=%s session=%s",
            key[:8],
            session_key,
            exc_info=True,
        )
