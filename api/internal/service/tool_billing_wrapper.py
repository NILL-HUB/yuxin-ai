"""工具执行计费包装：MCP / CLI / Skill / 内置工具的统一挂载点。

约定（与资源定价页一致）：资源行 `provider` 使用带类型前缀的键：
- `mcp:<provider_id>` / `cli:<provider_id>` / `skill:<source_key>` / `builtin:<provider_name>`
资源行不存在或价格为 0 时不包装——**未配置价格的工具保持原行为**，避免误扣。

只包同步工具：异步工具（async def）跳过并告警，等有明确异步计费方案再接入，
不在包装层做「同步转异步」这类套娃。
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


def _resource_id_for(provider_key: str, resource_kind: str) -> str:
    from internal.extension.database_extension import db
    from internal.model.model_pool_entity import ModelPoolConfig

    row = (
        db.session.query(ModelPoolConfig)
        .filter(
            ModelPoolConfig.provider == provider_key,
            ModelPoolConfig.model_type == resource_kind,
        )
        .one_or_none()
    )
    if row is None:
        return ""
    pricing_mode = str(getattr(row, "pricing_mode", "") or "").lower()
    if pricing_mode != "per_call":
        return ""
    if float(getattr(row, "price_per_call", 0) or 0) <= 0:
        return ""
    return str(row.id)


def _charge(
    account_id,
    *,
    resource_id: str,
    provider_key: str,
    resource_kind: str,
    source_type: str,
    feature_key: str,
    tool_name: str,
    task_id: str,
    params: dict,
) -> None:
    if not account_id or not resource_id:
        return
    import uuid

    from internal.service.resource_billing_service import charge_resource

    digest = hashlib.sha1(
        json.dumps(params, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:16]
    key = (
        f"{task_id}:{resource_kind}:{provider_key}:{tool_name}:{digest}"
        if str(task_id or "").strip()
        else ""
    )
    result = charge_resource(
        account_id,
        resource_id=resource_id,
        quantity=1,
        source_type=source_type,
        feature_key=feature_key,
        resource_kind=resource_kind,
        task_id=task_id,
        idempotency_key=key,
        description=f"{resource_kind} 工具调用（{tool_name}）",
        tool_name=tool_name,
        provider=provider_key,
    )
    if result.get("skipped") and result.get("reason") == "no_account":
        logger.debug("工具计费跳过（无账号） provider=%s tool=%s", provider_key, tool_name)


def wrap_callable(
    func,
    *,
    account_id,
    provider_key: str,
    resource_kind: str,
    source_type: str,
    feature_key: str,
    tool_name: str,
    task_id: str = "",
):
    """包装一个同步可调用对象；未配置价格的资源直接返回原函数。"""
    if not account_id:
        return func
    if inspect.iscoroutinefunction(func):
        logger.debug("异步工具暂不接入计费 provider=%s tool=%s", provider_key, tool_name)
        return func
    resource_id = _resource_id_for(provider_key, resource_kind)
    if not resource_id:
        return func

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        result = func(*args, **kwargs)
        try:
            _charge(
                account_id,
                resource_id=resource_id,
                provider_key=provider_key,
                resource_kind=resource_kind,
                source_type=source_type,
                feature_key=feature_key,
                tool_name=tool_name,
                task_id=task_id,
                params=kwargs,
            )
        except Exception:
            logger.warning(
                "工具计费失败 provider=%s tool=%s", provider_key, tool_name, exc_info=True
            )
        return result

    return wrapper


def wrap_builtin_tool(tool, *, account_id, provider_name: str, task_id: str = ""):
    """内置工具（BaseTool 实例）：替换同步 `_run`，覆盖所有 builtin 工具。"""
    if tool is None or not account_id:
        return tool
    # 搜索/数字人已有专用计费链路，避免重复扣费
    if provider_name in {"web_tools", "talking_video_tools"}:
        return tool
    run = getattr(tool, "_run", None)
    if run is None or inspect.iscoroutinefunction(run):
        return tool
    tool_name = str(getattr(tool, "name", "") or tool.__class__.__name__)
    wrapped = wrap_callable(
        run,
        account_id=account_id,
        provider_key=f"builtin:{provider_name}",
        resource_kind="builtin",
        source_type="builtin",
        feature_key="builtin_tool",
        tool_name=tool_name,
        task_id=task_id,
    )
    if wrapped is run:
        return tool
    tool._run = wrapped
    return tool


def wrap_langchain_tool(tool, *, account_id, provider_key: str, resource_kind: str, task_id: str = ""):
    """MCP/CLI/Skill 的 StructuredTool：包装底层 func 并重建工具定义。"""
    if tool is None or not account_id:
        return tool
    func = getattr(tool, "func", None)
    if func is None or inspect.iscoroutinefunction(func):
        return tool
    tool_name = str(getattr(tool, "name", "") or "")
    wrapped = wrap_callable(
        func,
        account_id=account_id,
        provider_key=provider_key,
        resource_kind=resource_kind,
        source_type=resource_kind,
        feature_key="mcp_tool" if resource_kind == "mcp" else (
            "cli_tool" if resource_kind == "cli" else "skill_run"
        ),
        tool_name=tool_name,
        task_id=task_id,
    )
    if wrapped is func:
        return tool
    try:
        from langchain_core.tools import StructuredTool

        return StructuredTool.from_function(
            func=wrapped,
            name=tool.name,
            description=tool.description,
            args_schema=getattr(tool, "args_schema", None),
            return_direct=getattr(tool, "return_direct", False),
        )
    except Exception:
        logger.warning("工具计费包装重建失败，保留原工具 name=%s", tool_name, exc_info=True)
        return tool
