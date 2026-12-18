"""模型故障转移与计费归因上下文（contextvars）。

模型调用层（RuntimeFallbackLanguageModelProxy）与 LLM 层统一记账都不持有请求对象，
但需要知道「这次调用属于哪个账号/消息/会话、属于哪类触发来源」：
- 用户会话内自然派生（user_turn）、用户主动操作（user_action）、
  用户委托的主动式/定时/记忆后台工作（user_delegated）：按公共 AI 配置可扣用户；
- 平台治理/基础设施（platform）：不扣用户，只写平台成本账。

由入口在真正调用 LLM 的那段代码里通过 `model_failover_scope(...)` / `set_model_failover_context`
注入；没有上下文时只写日志/平台事件，不伪造 routing_log（account_id 非空外键）。
跨线程/跨 Celery 任务时使用 `propagate_context()` 或在任务入口重建
`model_failover_scope`，避免计费/故障观测上下文静默丢失。
"""
from __future__ import annotations

import contextvars
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any, Callable

TRIGGER_USER_TURN = "user_turn"
TRIGGER_USER_ACTION = "user_action"
TRIGGER_USER_DELEGATED = "user_delegated"
TRIGGER_PLATFORM = "platform"
TRIGGER_KINDS = frozenset(
    {TRIGGER_USER_TURN, TRIGGER_USER_ACTION, TRIGGER_USER_DELEGATED, TRIGGER_PLATFORM}
)


@dataclass(frozen=True)
class ModelFailoverContext:
    account_id: Any = None
    message_id: Any = None
    conversation_id: Any = None
    invoke_from: str = ""
    entrypoint: str = ""
    trigger_kind: str = TRIGGER_USER_TURN
    activity_kind: str = ""
    activity_id: Any = None

    @property
    def attribution_id(self) -> Any:
        """账单聚合键：优先消息 id，其次任务/活动 id（主动式/定时运行等）。"""
        return self.message_id or self.activity_id

    def as_scope_kwargs(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "message_id": self.message_id,
            "conversation_id": self.conversation_id,
            "invoke_from": self.invoke_from,
            "entrypoint": self.entrypoint,
            "trigger_kind": self.trigger_kind,
            "activity_kind": self.activity_kind,
            "activity_id": self.activity_id,
        }


_MODEL_FAILOVER_CONTEXT: ContextVar[ModelFailoverContext | None] = ContextVar(
    "model_failover_context", default=None
)


def normalize_trigger_kind(value: Any) -> str:
    """把触发类别归一为白名单值（未知/空值按 user_turn 处理，保持旧行为）。"""
    text = str(value or "").strip().lower()
    if text in TRIGGER_KINDS:
        return text
    return TRIGGER_USER_TURN


def is_platform_trigger(value: Any) -> bool:
    return normalize_trigger_kind(value) == TRIGGER_PLATFORM


def trigger_kind_for_invoke_from(invoke_from: Any) -> str:
    """按会话来源推出默认触发类别；schedule（用户创建的定时任务）归用户委托。"""
    raw = str(getattr(invoke_from, "value", invoke_from) or "").strip().lower()
    if raw == "schedule":
        return TRIGGER_USER_DELEGATED
    return TRIGGER_USER_TURN


def get_model_failover_context() -> ModelFailoverContext | None:
    return _MODEL_FAILOVER_CONTEXT.get()


def inherited_billing_attrs() -> dict[str, Any]:
    """返回当前上下文的触发类别/活动归因，供嵌套调用点重建上下文时原样继承。

    中间层（Agent LLM 节点、直答流式轮次、编排指挥官）会用自己的账号/消息重设
    上下文；若不继承这三项，外层设置的「用户委托/定时任务/主动式」归因会被
    静默覆盖成默认 ``user_turn`` 并丢掉 activity_id。
    """
    prev = get_model_failover_context()
    if prev is None:
        return {
            "trigger_kind": TRIGGER_USER_TURN,
            "activity_kind": "",
            "activity_id": None,
        }
    return {
        "trigger_kind": prev.trigger_kind,
        "activity_kind": prev.activity_kind,
        "activity_id": prev.activity_id,
    }


def set_model_failover_context(
    *,
    account_id: Any = None,
    message_id: Any = None,
    conversation_id: Any = None,
    invoke_from: str = "",
    entrypoint: str = "",
    trigger_kind: str = TRIGGER_USER_TURN,
    activity_kind: str = "",
    activity_id: Any = None,
) -> Token:
    return _MODEL_FAILOVER_CONTEXT.set(
        ModelFailoverContext(
            account_id=account_id,
            message_id=message_id,
            conversation_id=conversation_id,
            invoke_from=str(invoke_from or ""),
            entrypoint=str(entrypoint or ""),
            trigger_kind=normalize_trigger_kind(trigger_kind),
            activity_kind=str(activity_kind or ""),
            activity_id=activity_id,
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
    trigger_kind: str = TRIGGER_USER_TURN,
    activity_kind: str = "",
    activity_id: Any = None,
):
    token = set_model_failover_context(
        account_id=account_id,
        message_id=message_id,
        conversation_id=conversation_id,
        invoke_from=invoke_from,
        entrypoint=entrypoint,
        trigger_kind=trigger_kind,
        activity_kind=activity_kind,
        activity_id=activity_id,
    )
    try:
        yield
    finally:
        reset_model_failover_context(token)


def propagate_context(target: Callable[..., Any]) -> Callable[..., Any]:
    """把**调用方当前** contextvars 快照包装到线程/线程池任务里。

    用法：
    - ``threading.Thread(target=propagate_context(work))``
    - ``pool.submit(propagate_context(work), arg)``

    为什么必须有：contextvar 不会自动跨线程复制，记忆召回/旁白摘要/主页路由等
    线程池若裸传入函数，`model_failover_context` 会丢，导致会话内衍生费用既扣不到
    也归不到当前消息。
    """
    snapshot = contextvars.copy_context()

    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        return snapshot.run(target, *args, **kwargs)

    return _wrapped
