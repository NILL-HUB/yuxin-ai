"""工具计费开关（**不是**公共 AI 功能）。

这 4 个 feature_key 只被计费链路读取：
`tool_billing_wrapper` / `api_tool_billing_service` → `charge_resource` →
`resource_billing_service.feature_billable(feature_key)`，只消费 `billable` 字段。

它们**不绑定模型**、不经过 `get_feature_model()`：
- 内置工具 / MCP / 技能 / API 工具由 Agent 自己的 LLM 决定并调用，
  工具执行本身不再额外发起 LLM 调用；
- 因此它们不属于「公共 AI 配置」的模型绑定目录，统一由
  「工具管理 → 凭证与计费 → 谁来付钱」管理（唯一一套开关实现）。

存储仍复用 `public_ai_feature_config`（唯一 `feature_billable` 闸门），
以 `feature_category='tool'` 与 AI 功能区分；不新建第二套计费开关存储。
"""

from __future__ import annotations

from typing import Any

#: 工具计费开关清单。`model_type='billing'` 不是模型类型——只为让一键配置/
#: 模型下拉的类型匹配显式跳过它们；公共 AI 目录按 `feature_category='tool'` 排除。
TOOL_BILLING_SWITCHES: list[dict[str, Any]] = [    {
        "feature_key": "builtin_tool",
        "feature_name": "内置工具调用",
        "feature_category": "tool",
        "feature_description": "平台内置工具按次计费（需在资源定价页为具体工具配置价格）",
        "model_type": "billing",
        "fallback_tier": "1",
        "billable": True,
    },
    {
        "feature_key": "mcp_tool",
        "feature_name": "MCP 工具调用",
        "feature_category": "tool",
        "feature_description": "MCP 工具按次计费（需在资源定价页为具体 provider 配置价格）",
        "model_type": "billing",
        "fallback_tier": "1",
        "billable": True,
    },
    {
        "feature_key": "skill_run",
        "feature_name": "技能执行",
        "feature_category": "tool",
        "feature_description": "技能 / CLI 按次计费（需在资源定价页为具体技能配置价格）",
        "model_type": "billing",
        "fallback_tier": "1",
        "billable": True,
    },
    {
        "feature_key": "api_tool",
        "feature_name": "API 工具调用",
        "feature_category": "tool",
        "feature_description": "自定义 API 工具与联网搜索按次计费；凭证在模型池 KEY 池，价格在 api_tool 资源行",
        "model_type": "billing",
        "fallback_tier": "1",
        "billable": True,
    },
]

#: 供 `get_feature_model()` 做零 DB 的误用拦截（这些 key 只能被 feature_billable 读取）。
TOOL_BILLING_SWITCH_KEYS: frozenset[str] = frozenset(
    item["feature_key"] for item in TOOL_BILLING_SWITCHES
)

