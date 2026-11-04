"""运行时工具身份注入（唯一入口）。

为什么需要：`ToolGovernancePolicy` / `tool_usage_daily` / 淘汰扫描 / 自动审批
都要用标准 `tool_id`（`{source_type}:{parts}`）定位到具体工具。但各来源的工具
在运行时由不同工厂构建，此前只有 `agent_binding` 能精确解析，builtin/API/MCP/
skill/workflow/CLI 全部落到 `unknown:__unresolved__`，治理策略因此静默放行。

约定：**构建处注入，不在治理门里反查**。工厂天然知道自己的身份，反查会形成
第二套解析规则（name→id 映射），一旦重名就错。

`stamp_tool_id` 对不支持 metadata 的对象静默跳过（某些内置工具是纯 pydantic
模型），不影响工具可用性。
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)


def make_tool_id(source_type: str, *parts: Any) -> str:
    """生成标准 tool_id：`{source_type}:{parts...}`。

    与 `internal.service.tool_inventory_service.build_tool_id` 同一格式；
    放在无依赖的 lib 层，供工具工厂直接使用，避免 factory ↔ service 循环导入。
    """
    return ":".join([str(source_type), *[str(part) for part in parts]])


def stamp_tool_id(tool: Any, tool_id: str) -> Any:
    """把标准 tool_id 写入工具 metadata（best-effort，失败不影响工具本身）。"""
    return stamp_tool_metadata(tool, tool_id=tool_id)


def stamp_tool_metadata(tool: Any, **values: Any) -> Any:
    if tool is None:
        return tool
    try:
        metadata = getattr(tool, "metadata", None)
        merged = dict(metadata) if isinstance(metadata, dict) else {}
        merged.update({key: value for key, value in values.items() if value is not None})
        tool.metadata = merged
    except Exception:
        logger.debug("tool metadata stamp skipped", exc_info=True)
    return tool
