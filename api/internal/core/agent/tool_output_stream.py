"""工具增量输出的上下文通道（Agent → 工具 → 进度事件）。

工具（目前是 ``os_terminal``）在长任务执行中需要把 stdout/stderr 增量回传给会话
进度层，但工具本身不持有队列/事件 id（它的构造在会话边界之外）。这里用
``contextvars`` 在 ``FunctionCallAgent._tools_node`` 调用工具前注入一个 emitter：

- 工具只负责 ``emit({"type": "stdout"|"stderr", "data": "..."})``；
- 进度载荷的构造（有界预览、打码、event_id/同批字段）与发布仍由 Agent 层完成，
  保证 ``user_progress`` 仍是进度的单一权威。

contextvar 在同一线程内可见；``_tools_node`` 是同步节点，工具 ``invoke`` 也在同
线程执行，因此无需跨线程传递。若工具在别的线程执行（如子代理的 to_thread），
需要调用方自行复制 context（``contextvars.copy_context().run``）。
"""

from __future__ import annotations

import contextvars
from typing import Any, Callable

# emitter 收到的是 worker 的原始帧：{"type": "stdout"|"stderr", "data": str}
ToolOutputEmitter = Callable[[dict[str, Any]], None]

# 后台任务注册器：工具启动后台任务成功后调用 (task_id, payload)，
# 由 Agent 层启动 watcher（轮询 /exec_status → 实时进度 + 终态回投）。
BackgroundTaskRegistrar = Callable[[str, dict[str, Any]], None]

_current_tool_output_emitter: contextvars.ContextVar[ToolOutputEmitter | None] = (
    contextvars.ContextVar("current_tool_output_emitter", default=None)
)
_current_background_task_registrar: contextvars.ContextVar[BackgroundTaskRegistrar | None] = (
    contextvars.ContextVar("current_background_task_registrar", default=None)
)


def set_tool_output_emitter(emitter: ToolOutputEmitter | None):
    """注入当前工具的输出 emitter；返回 token，调用方必须在 finally 中 reset。"""
    return _current_tool_output_emitter.set(emitter)


def reset_tool_output_emitter(token) -> None:
    """恢复注入前的 emitter（与 set_tool_output_emitter 成对使用）。"""
    _current_tool_output_emitter.reset(token)


def current_tool_output_emitter() -> ToolOutputEmitter | None:
    """读取当前 emitter；无 Agent 上下文（如独立工具测试）时返回 None。"""
    return _current_tool_output_emitter.get()


def set_background_task_registrar(registrar: BackgroundTaskRegistrar | None):
    """注入后台任务注册器；返回 token，调用方必须在 finally 中 reset。"""
    return _current_background_task_registrar.set(registrar)


def reset_background_task_registrar(token) -> None:
    """恢复注入前的注册器（与 set_background_task_registrar 成对使用）。"""
    _current_background_task_registrar.reset(token)


def current_background_task_registrar() -> BackgroundTaskRegistrar | None:
    """读取当前后台任务注册器；无 Agent 上下文时返回 None（任务照跑，靠 task_id 查询）。"""
    return _current_background_task_registrar.get()
