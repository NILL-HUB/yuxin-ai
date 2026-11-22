"""设备后台任务（DeviceJob）统一入口。

**为什么需要**：请求时长 ≠ 任务时长。过去设备端把两者绑在一起——`/exec` 与
`/exec_background` 共用 `min(timeout, 300s)`，导致视频拆解、批量渲染、大批量
文件处理只要超过 5 分钟必死。现在长任务一律走后台：调用方秒级拿到 `task_id`，
进度与终态由 Agent 侧 watcher 回投，或调用方用 `task_id` 主动查询/停止。

**唯一权威**：工具不要再自己拼 `/exec_background` / `/exec_status` / `/exec_kill`
的 payload，也不要各自复制「启动后注册 watcher」这段逻辑——一律走本模块。

时序预算（与 `api/scripts/os_automation_worker.py` 同源）：

| 层 | 默认 | 语义 |
| --- | --- | --- |
| 前台请求 | 300s | 同步命令上限；长任务不要走前台 |
| 任务软预算 | 30min | `/exec_status` 返回 `over_budget=true`，只提示不杀 |
| 任务硬天花板 | 4h | 超时 kill 进程树，终态给出可读超时 |
"""

from __future__ import annotations

import logging
from typing import Any

from internal.core.agent.tool_output_stream import current_background_task_registrar

from .worker_client import call_host_worker

logger = logging.getLogger(__name__)

# 与 worker 侧 TERMINAL_MAX_TIMEOUT_SECONDS 对齐：前台单次同步命令上限
FOREGROUND_MAX_TIMEOUT_SECONDS = 300
# 与 worker 侧 _BACKGROUND_EXEC_TTL_SECONDS 对齐：终态结果保留时长
TASK_RESULT_TTL_SECONDS = 1800


def clamp_foreground_timeout(
    value: Any,
    *,
    default: int = 60,
    cap: int = FOREGROUND_MAX_TIMEOUT_SECONDS,
) -> int:
    """前台命令超时裁剪（唯一权威）：1..300 秒；工具可再收窄（cap）。"""
    try:
        seconds = int(value or default)
    except (TypeError, ValueError):
        seconds = default
    limit = max(1, min(int(cap or FOREGROUND_MAX_TIMEOUT_SECONDS), FOREGROUND_MAX_TIMEOUT_SECONDS))
    return max(1, min(seconds, limit))


def clamp_job_timeout(value: Any, *, default: int = 3600, ceiling: int | None = None) -> int:
    """后台任务超时裁剪：默认 1h；上限 = admin 配置（缺省按硬天花板 4h，留 60s 收尾）。"""
    try:
        seconds = int(value or default)
    except (TypeError, ValueError):
        seconds = default
    limit = int(ceiling) if ceiling else (4 * 3600)
    limit = max(60, min(limit, 24 * 3600)) - 60
    return max(60, min(seconds, max(60, limit)))


# ── 设备侧时限：admin runtime_limits 是权威，env 只是 worker 侧保护 ──────────────
# 键名前缀 `device_` 统一收在本 section；worker 侧对应 env 仅作硬上限兜底
# （admin 配成 30 天也突破不了 worker 的 env 上限，避免把设备进程拖死）。
_DEVICE_TIMEOUT_DEFAULTS: dict[str, int] = {
    "device_background_max_timeout_seconds": 4 * 3600,
    "device_background_soft_budget_seconds": 30 * 60,
    "device_defrag_max_timeout_seconds": 4 * 3600,
    "device_mover_timeout_seconds": 2 * 3600,
}
_DEVICE_TIMEOUT_CEILINGS: dict[str, int] = {
    "device_background_max_timeout_seconds": 24 * 3600,
    "device_background_soft_budget_seconds": 12 * 3600,
    "device_defrag_max_timeout_seconds": 12 * 3600,
    "device_mover_timeout_seconds": 4 * 3600,
}


def resolve_device_timeouts() -> dict[str, int]:
    """读取设备侧时限（管理员在 `/admin/global-control-config` 的 runtime_limits 调整）。

    返回四个键（见 `_DEVICE_TIMEOUT_DEFAULTS`）。DB 不可用/未配置时回退默认值；
    任何值都会被夹到 `_DEVICE_TIMEOUT_CEILINGS`，保证 admin 笔误不会让设备进程
    跑成僵尸。
    """
    raw: dict[str, Any] = {}
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        raw = GlobalControlConfigService().get_config("runtime_limits") or {}
    except Exception:  # noqa: BLE001 - 配置不可读写时按默认值工作
        logger.warning("读取 runtime_limits 失败，设备时限使用默认值", exc_info=True)
        raw = {}
    resolved: dict[str, int] = {}
    for key, default in _DEVICE_TIMEOUT_DEFAULTS.items():
        ceiling = _DEVICE_TIMEOUT_CEILINGS[key]
        try:
            value = int(raw.get(key, default))
        except (TypeError, ValueError):
            value = default
        resolved[key] = max(60, min(value, ceiling))
    return resolved


def _identity(payload: dict[str, Any]) -> dict[str, Any]:
    """设备解析所需的身份字段（按账号/指定设备解析 bridge）。"""
    return {
        "requester": str(payload.get("requester") or ""),
        "device_id": str(payload.get("device_id") or ""),
    }


def start_background_job(
    payload: dict[str, Any], *, error_prefix: str = "启动后台任务失败"
) -> dict[str, Any]:
    """启动后台任务；有 Agent 上下文时注册 watcher（实时进度 + 终态回投）。

    Returns:
        worker 响应：``{ok, background: true, task_id, status: "running", ...}``。
    """
    result = call_host_worker(
        payload, purpose="/exec_background", error_prefix=error_prefix, timeout=60
    )
    if isinstance(result, dict) and result.get("ok") and result.get("task_id"):
        registrar = current_background_task_registrar()
        if registrar is not None:
            try:
                registrar(str(result["task_id"]), payload)
            except Exception:  # noqa: BLE001 - 注册失败不影响任务执行
                logger.warning("后台任务注册 watcher 失败", exc_info=True)
    return result


def query_background_job(
    task_id: str, *, payload: dict[str, Any], error_prefix: str = "查询后台任务失败"
) -> dict[str, Any]:
    """查询任务状态；运行中可看输出预览，终态附带完整结果。"""
    return call_host_worker(
        {"task_id": str(task_id), **_identity(payload)},
        purpose="/exec_status",
        error_prefix=error_prefix,
        timeout=60,
    )


def kill_background_job(
    task_id: str, *, payload: dict[str, Any], error_prefix: str = "停止后台任务失败"
) -> dict[str, Any]:
    """终止后台任务（杀整棵进程树；停止指令可早于进程启动）。"""
    return call_host_worker(
        {"task_id": str(task_id), **_identity(payload)},
        purpose="/exec_kill",
        error_prefix=error_prefix,
        timeout=60,
    )


def background_job_result(status: dict[str, Any]) -> dict[str, Any]:
    """把 ``/exec_status`` 响应归一成「与前台一致」的结果结构。

    worker 终态里已带 ``result``（原始 `_exec_operation` 结果）；缺失时用状态字段
    兜底，保证 watcher 构造工具卡时字段语义一致。
    """
    if not isinstance(status, dict):
        return {"ok": False, "error": "后台任务状态不可读"}
    result = status.get("result")
    if isinstance(result, dict):
        return result
    return {
        "ok": str(status.get("status") or "") == "success",
        "exit_code": status.get("exit_code"),
        "stdout": str(status.get("output_preview") or ""),
        "error": str(status.get("error") or ""),
    }
