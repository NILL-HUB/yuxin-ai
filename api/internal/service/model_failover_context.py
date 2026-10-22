"""模型故障转移的观测上下文（contextvars）。

模型调用层（RuntimeFallbackLanguageModelProxy）不持有请求对象，但故障记录需要
知道「这次失败属于哪个账号/消息/会话」。由 Agent 在真正调用 LLM 的那段代码里
用 `model_failover_scope(...)` 注入，代理在报告失败时读取；没有上下文时只写日志，
不伪造 routing_log（routing_log.account_id 是非空外键，不能凭空造）。
"""
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ModelFailoverContext:
    account_id: Any = None
    message_id: Any = None
    conversation_id: Any = None
    invoke_from: str = ""
    entrypoint: str = ""


_MODEL_FAILOVER_CONTEXT: ContextVar[ModelFailoverContext | None] = ContextVar(
    "model_failover_context", default=None
)


def get_model_failover_context() -> ModelFailoverContext | None:
    return _MODEL_FAILOVER_CONTEXT.get()


def set_model_failover_context(
    *,
    account_id: Any = None,
    message_id: Any = None,
    conversation_id: Any = None,
    invoke_from: str = "",
    entrypoint: str = "",
) -> Token:
    return _MODEL_FAILOVER_CONTEXT.set(
        ModelFailoverContext(
            account_id=account_id,
            message_id=message_id,
            conversation_id=conversation_id,
            invoke_from=str(invoke_from or ""),
            entrypoint=str(entrypoint or ""),
        )
    )


def reset_model_failover_context(token: Token) -> None:
    try:
        _MODEL_FAILOVER_CONTEXT.reset(token)
    except (ValueError, RuntimeError):
        # token 已被其他上下文重置时不阻塞业务调用（观测信息不值得让请求失败）
        pass


@contextmanager
def model_failover_scope(
    *,
    account_id: Any = None,
    message_id: Any = None,
    conversation_id: Any = None,
    invoke_from: str = "",
    entrypoint: str = "",
):
    token = set_model_failover_context(
        account_id=account_id,
        message_id=message_id,
        conversation_id=conversation_id,
        invoke_from=invoke_from,
        entrypoint=entrypoint,
    )
    try:
        yield
    finally:
        reset_model_failover_context(token)
