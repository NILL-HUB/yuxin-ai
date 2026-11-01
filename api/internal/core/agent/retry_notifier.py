"""模型重试的可见事件（请求级上下文）。

模型网关（``RuntimeFallbackLanguageModelProxy``）在每次重试退避前调用
``notify_retry``；Agent 在 ``_llm_node`` 里注册发布器，把「正在自动重试」推成
用户可见的进度行。没有注册发布器时（定时任务/非对话调用）静默跳过。

为什么用 ContextVar：重试发生在工具/LLM 调用的深层，给每一层加回调参数会污染
大量签名；ContextVar 与既有 execution_target / failover 上下文同模式。
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any, Callable

_RETRY_NOTIFIER: ContextVar[Callable[[dict[str, Any]], None] | None] = ContextVar(
    "agent_retry_notifier", default=None
)


def set_retry_notifier(notifier: Callable[[dict[str, Any]], None] | None) -> Token:
    return _RETRY_NOTIFIER.set(notifier)


def reset_retry_notifier(token: Token | None) -> None:
    if token is None:
        return
    try:
        _RETRY_NOTIFIER.reset(token)
    except (ValueError, RuntimeError):
        pass


def notify_retry(
    *,
    attempt: int,
    max_attempts: int,
    delay_ms: int,
    reason: str = "",
) -> None:
    """通知一次即将发生的模型重试；无发布器时静默。"""
    notifier = _RETRY_NOTIFIER.get()
    if not callable(notifier):
        return
    try:
        notifier(
            {
                "attempt": int(attempt),
                "max_attempts": int(max_attempts),
                "delay_ms": int(delay_ms),
                "reason": str(reason or ""),
            }
        )
    except Exception:
        # 可观测性失败绝不能打断重试主流程
        pass
