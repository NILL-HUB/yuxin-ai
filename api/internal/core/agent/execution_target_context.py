"""执行目标的请求级上下文（Agent 工具调用期间生效）。

为什么用 ContextVar 而不是给每个工具加参数：
- 设备解析发生在工具内部（以及它们调用的渲染/平台/本地库服务里），
  逐层传参会把执行目标漏进十几个工具的 payload；
- `run_in_app_context` 会复制 contextvars，Agent 的工具线程仍能读到目标；
- 未设置时返回 None，非 Agent 的历史后台调用保持原有「默认设备」行为，
  不会因为本次改造误伤渲染/发布等独立链路。

单一入口：工具循环调用工具前 set，finally reset；
解析器只读 `current_execution_target()`，不得各自判断 scope。
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Optional

from internal.entity.execution_target_entity import ExecutionTarget

_CURRENT_EXECUTION_TARGET: ContextVar[Optional[ExecutionTarget]] = ContextVar(
    "current_execution_target", default=None
)


def set_execution_target(target: ExecutionTarget | None) -> Token:
    return _CURRENT_EXECUTION_TARGET.set(target)


def reset_execution_target(token: Token | None) -> None:
    if token is None:
        return
    try:
        _CURRENT_EXECUTION_TARGET.reset(token)
    except (ValueError, RuntimeError):
        # 跨线程/生成器边界 reset 可能失败；宁可保留目标，也不要抛错打断工具执行
        pass


def current_execution_target() -> ExecutionTarget | None:
    return _CURRENT_EXECUTION_TARGET.get()


def device_target_or_error() -> tuple[str, dict | None]:
    """设备专属工具/任务派发前的守卫。

    返回 ``(device_id, error_result)``：
    - 设备目标：返回 device_id，无错误；
    - 云端目标且未显式选设备：返回统一 `device_required` + hard_stop 结果，
      调用方直接作为工具结果返回，禁止继续派发本机任务；
    - 未注入目标（legacy 后台/工作台直调）：返回空 device_id、无错误，
      保留旧的「默认设备」解析行为。
    """
    target = current_execution_target()
    if target is None:
        return "", None
    if target.is_cloud:
        from internal.service.desktop_bridge_resolver import (
            CLOUD_DEVICE_REQUIRED_MESSAGE,
        )

        return "", {
            "ok": False,
            "error": CLOUD_DEVICE_REQUIRED_MESSAGE,
            "error_code": "device_required",
            "hard_stop": True,
            "fallback_forbidden": ["os_terminal", "execute_code", "web_extract"],
        }
    return target.device_id, None


def run_with_device_context(device_id: str, fn):
    """在 Celery 任务中恢复发起时的设备目标（空=保留 legacy 默认解析）。"""
    normalized = str(device_id or "").strip()
    token = (
        set_execution_target(ExecutionTarget.device(normalized)) if normalized else None
    )
    try:
        return fn()
    finally:
        reset_execution_target(token)
