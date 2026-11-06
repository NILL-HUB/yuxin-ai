"""API 工具按次计费（用户承担）——统一内核 `charge_resource` 的薄封装。

与搜索、数字人、MCP/CLI/Skill 共用同一本账（billing_usage_event）：
- 计费对象 = 发起调用的登录账号；无账号/特性不计费时仍记成本（系统承担）；
- 幂等键 = task_id + provider + tool + 参数摘要（同一任务同参数重试只扣一次）。
"""

from __future__ import annotations

import hashlib
import logging
from uuid import UUID

logger = logging.getLogger(__name__)

API_TOOL_FEATURE_KEY = "api_tool"
API_TOOL_USAGE_SOURCE = "api_tool"
API_TOOL_CONSUME_DESCRIPTION = "API 工具调用"


def feature_billable() -> bool:
    """API 工具调用是否由用户承担（admin 公共 AI 配置的 billable 开关）。"""
    from internal.service.resource_billing_service import feature_billable as _feature_billable

    return _feature_billable(API_TOOL_FEATURE_KEY)


def charge_api_tool(
    account_id: UUID | str | None,
    *,
    model_id: str,
    task_id: str,
    provider: str,
    tool_name: str,
    params_digest: str = "",
) -> dict:
    """按量计费：成功调用后触发；无定价/无账号时由内核跳过并记成本。"""
    from internal.service.resource_billing_service import charge_resource

    digest = params_digest or hashlib.sha1(
        f"{provider}:{tool_name}".encode("utf-8")
    ).hexdigest()[:16]
    idempotency_key = ""
    if str(task_id or "").strip():
        idempotency_key = f"{task_id}:api_tool:{provider}:{tool_name}:{digest}"
    return charge_resource(
        account_id,
        resource_id=model_id,
        quantity=1,
        source_type=API_TOOL_USAGE_SOURCE,
        feature_key=API_TOOL_FEATURE_KEY,
        resource_kind=API_TOOL_USAGE_SOURCE,
        task_id=task_id,
        idempotency_key=idempotency_key,
        description=f"{API_TOOL_CONSUME_DESCRIPTION}（{provider}）",
        tool_name=tool_name,
        provider=provider,
    )
