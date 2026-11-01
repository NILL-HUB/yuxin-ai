from __future__ import annotations

import json
import logging
from typing import Any

from internal.core.agent.entities.queue_entity import QueueEvent

logger = logging.getLogger(__name__)


_TIMEOUT_HINTS = (
    "timeout",
    "timed out",
    "deadline exceeded",
    "504",
)

# 用户可读的终态文案与稳定错误码（SSE error/timeout 帧的 error_code 来源）。
# 内部异常文本只写日志，绝不下发给前端。
_USER_TIMEOUT_MESSAGE = "本次执行超时，请稍后重试"
_USER_ERROR_MESSAGE = "本次执行未成功完成，请稍后重试"
ERROR_CODE_TIMEOUT = "agent_timeout"
ERROR_CODE_DEFAULT = "agent_execution_failed"


def classify_failure_event(error: Any) -> QueueEvent:
    """将异常归类为 timeout / error 终态事件。

    这里不依赖具体 provider 异常类型，只依赖类名和消息文本，避免耦合。
    """
    if isinstance(error, TimeoutError):
        return QueueEvent.TIMEOUT

    error_type_name = type(error).__name__.lower()
    error_module = type(error).__module__.lower()
    error_text = str(error or "").strip().lower()
    normalized = " ".join([error_type_name, error_module, error_text]).strip()

    if any(hint in normalized for hint in _TIMEOUT_HINTS):
        return QueueEvent.TIMEOUT

    return QueueEvent.ERROR


def failure_error_code(error: Any) -> str:
    """返回稳定的结构化错误码（与具体异常文案解耦）。"""
    return (
        ERROR_CODE_TIMEOUT
        if classify_failure_event(error) == QueueEvent.TIMEOUT
        else ERROR_CODE_DEFAULT
    )


def build_failure_observation(error: Any, context: str = "") -> str:
    """构造用户可读的失败说明文本。

    历史缺陷：这里直接拼 ``str(error)``，把 asyncpg 的
    ``badly formed hexadecimal UUID string`` 原样塞进 SSE error 帧。
    现在只保留中文语境（context）+ 归类后的用户文案，内部异常类型/文本写入日志。

    用户文案按失败语义选择（网络波动/限流/鉴权/上下文超长/能力缺失…），
    不再所有错误都显示同一句「请稍后重试」——用户需要知道能不能重试。
    """
    from internal.core.agent.failure_policy import classify_exception

    code = failure_error_code(error)
    failure = classify_exception(error)
    normalized_context = str(context or "").strip()
    logger.warning(
        "执行失败（详情仅记日志）: error_code=%s failure_kind=%s retryable=%s "
        "context=%s error_type=%s detail=%s",
        code,
        failure.kind,
        failure.retryable,
        normalized_context or "-",
        type(error).__name__,
        str(error or "").strip()[:2000],
    )

    base_message = (
        _USER_TIMEOUT_MESSAGE
        if code == ERROR_CODE_TIMEOUT
        else (failure.user_hint or _USER_ERROR_MESSAGE)
    )
    if normalized_context:
        return f"{normalized_context}：{base_message}"
    return base_message


def decorate_failure_frame(
    frame: Any,
    *,
    error_code: str = "",
    replace_observation: bool = False,
) -> Any:
    """为 SSE error/timeout 帧补齐结构化 error_code（可选替换内部异常文本）。

    - 单/多智能体路径的失败文案已由 ``build_failure_observation`` 中文化，
      此处只补 ``error_code``；
    - 直答执行器会把 ``str(exception)`` 直接放进 observation，调用方传
      ``replace_observation=True`` 由本函数统一脱敏并记录原始原因。

    非 error/timeout 帧原样返回，避免影响正常事件。
    """
    if not isinstance(frame, str):
        return frame
    if not (frame.startswith("event: error") or frame.startswith("event: timeout")):
        return frame
    if "data:" not in frame:
        return frame

    try:
        event_name = frame[len("event:"):].split("\n", 1)[0].strip()
        payload = json.loads(frame.split("data:", 1)[1].strip())
        if not isinstance(payload, dict):
            return frame

        resolved_code = error_code or (
            ERROR_CODE_TIMEOUT
            if event_name == QueueEvent.TIMEOUT.value
            else ERROR_CODE_DEFAULT
        )
        if replace_observation:
            original = str(payload.get("observation") or "").strip()
            logger.warning(
                "失败帧已脱敏: event=%s error_code=%s detail=%s",
                event_name,
                resolved_code,
                original[:2000],
            )
            payload["observation"] = (
                _USER_TIMEOUT_MESSAGE
                if event_name == QueueEvent.TIMEOUT.value
                else _USER_ERROR_MESSAGE
            )
        payload["error_code"] = resolved_code
        return (
            f"event: {event_name}\n"
            f"data:{json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
        )
    except Exception:
        # 帧格式异常时保持原样（下游仍能按原始 SSE 解析），不吞掉帧本身。
        logger.warning("失败帧结构化失败，保持原样下发", exc_info=True)
        return frame
