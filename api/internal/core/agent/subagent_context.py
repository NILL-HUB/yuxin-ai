"""子代理宿主上下文（ContextVar，单一权威）。

## 为什么需要（2026-11-24，参照 ZCode 4.0 session-control 设计）

主代理要能**主动派单**（`spawn_subagent`）——但工具运行在 Agent 循环里，拿不到
「宿主 Agent 的 agent_class / agent_config / llm / 工具解析器 / 事件发射器」这些
装配期对象。若让工具自己重新装配一套，就会出现第二套执行语义（重复解析工具、
丢失宿主上下文、绕过执行位置过滤）。

因此主链路在**装配工具时**把宿主执行上下文放进本 ContextVar；spawn 工具只读它，
按宿主配置起子代理线程。与 `execution_target_context` 同模式（ContextVar + 只读
解析器），避免把宿主对象塞进工具的构造参数。

## 安全边界（对齐 ZCode）

- 模型输入**不能**提供身份、权限、agent_class、llm 或任意路径；
- 本上下文只由主链路注入，工具侧只读；
- 子代理的工具仍走宿主的 `subtask_tool_resolver`（含执行位置过滤），不新开工具来源。
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

__all__ = [
    "SubagentHostContext",
    "current_subagent_host",
    "reset_subagent_host",
    "set_subagent_host",
]


@dataclass
class SubagentHostContext:
    """宿主 Agent 的执行上下文快照（spawn 子代理所需的最小集合）。"""

    account_id: str = ""
    conversation_id: str = ""
    message_id: str = ""
    # 父 run（对话 run_id；用于把子代理归属到同一任务并支持 list 按父过滤）
    parent_run_id: str = ""
    # 调用来源与思考强度：审批复活重建执行环境时沿用（与 chat() 入参同语义）
    invoke_from: str = ""
    reasoning_effort: str = ""
    # 执行目标（ExecutionTarget）：子代理工具解析必须沿用同一层过滤，
    # 否则云端会话的子代理/复活会绕过「云端不装配本机工具」。
    execution_target: Any = None
    agent_class: Any = None
    agent_config: Any = None
    # 子代理 LLM 解析：callable(item) -> llm；由宿主注入（含档位/降级）
    llm_resolver: Optional[Callable[[Any], Any]] = None
    # 子任务工具解析：callable(item) -> list[BaseTool]；含执行位置过滤
    tool_resolver: Optional[Callable[[Any], Any]] = None
    # 事件发射：callable(thought)；宿主把它转到主流 SSE（进度/交互事件）
    event_emitter: Optional[Callable[[Any], None]] = None
    # 子代理身份解析：callable(agent_id) -> identity | None
    identity_resolver: Optional[Callable[[str], Any]] = None
    # 共享记忆（子代理只读继承，不写回）
    long_term_memory: str = ""
    user_memory: str = ""
    user_goals: str = ""
    turn_context_sections: list = field(default_factory=list)
    history: list = field(default_factory=list)
    # 取消令牌：父 run 取消时子代理一并收口
    cancel_token: Any = None

    def is_usable(self) -> bool:
        return bool(self.agent_class and self.account_id)


_CURRENT: ContextVar[Optional[SubagentHostContext]] = ContextVar(
    "subagent_host_context", default=None
)


def set_subagent_host(context: SubagentHostContext) -> Any:
    """主链路装配工具时注入；返回 token 供 finally 复位。"""
    return _CURRENT.set(context)


def reset_subagent_host(token: Any) -> None:
    try:
        _CURRENT.reset(token)
    except Exception:  # noqa: BLE001 - 上下文错配不该打断主链路
        pass


def current_subagent_host() -> Optional[SubagentHostContext]:
    """工具侧只读解析器；未注入（后台/定时任务/单测）返回 None。"""
    return _CURRENT.get()
