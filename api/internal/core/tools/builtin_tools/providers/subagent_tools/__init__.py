"""主代理对子代理的掌控工具（派单/催办/定向等待/列状态）。

``__init__`` 必须导出与工具名同名的符号：BuiltinProviderManager 用
``dynamic_import("...providers.subagent_tools", tool_name)`` 取工具工厂。
"""

from .subagent_tools import (
    list_subagents,
    send_to_subagent,
    spawn_subagent,
    wait_subagent,
)

__all__ = [
    "spawn_subagent",
    "send_to_subagent",
    "wait_subagent",
    "list_subagents",
]
