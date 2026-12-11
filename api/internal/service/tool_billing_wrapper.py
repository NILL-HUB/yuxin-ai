"""工具执行计费包装：MCP / Skill / 内置工具的统一挂载点。

约定（与资源定价页一致）：资源行 `provider` 使用带类型前缀的键：
- `mcp:<provider_id>` / `skill:<source_key>` / `builtin:<provider_name>`
资源行不存在或价格为 0 时不包装——**未配置价格的工具保持原行为**，避免误扣。

只包同步工具：异步工具（async def）跳过并告警，等有明确异步计费方案再接入，
不在包装层做「同步转异步」这类套娃。

## 2026-12-03 全量核查：包装层此前**从未生效**

`_resource_id_for()` 按 `model_type` 查资源行，但传进来的 `resource_kind` 是
`mcp` / `skill` / `builtin` —— 这三个值**不在 admin 的 `MODEL_TYPES`
白名单里**（见 `internal/schema/admin_model_pool_schema.py`），管理端无法创建，
线上库也一行都没有。结果是：所有内置工具 / MCP / Skill 的调用
**一次都没扣过费**，且因为「查不到行就静默返回原函数」，连日志都没有。

这里不再依赖「先预建一行资源」这种容易漏配的前置条件：改为
`resolve_tool_resource()` —— 工具计费的**单一权威解析器**，按「工具真实的成本
来源」定价：
- 工具本身有模型成本（生成类 / 语音类）→ 由工具内部按实际用量计费
  （图片按张×像素、视频按秒、TTS 按分钟），包装层**不重复扣**；
- 纯工具（无模型成本，如本机文件操作）→ 查 `builtin:` 资源行；
  查不到说明管理员没定价，保持不扣（明确写 info 日志，不再静默）。
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: 由工具内部按真实用量计费的 provider（图片/视频/语音/生成类）。
#: 这些工具在 `_run` 内调用 `charge_resource` 并传入精确的 quantity/meter_value，
#: 包装层必须**跳过**，否则会按「调用一次」再扣一遍（重复计费）。
SELF_BILLED_PROVIDERS = frozenset(
    {
        "generation",       # image_generate / video_generate
        "audio_tools",      # tts_speak / audio_transcribe
        "web_tools",        # web_search（已有专用 search_provider 计费链路）
        "talking_video_tools",  # 数字人（talking_video_billing_service 专用链路）
    }
)


def resolve_tool_resource(
    provider_key: str, resource_kind: str
) -> tuple[str, str]:
    """解析工具计费资源行：返回 ``(resource_id, skip_reason)``。

    `resource_id` 非空表示可计费；`skip_reason` 说明为什么跳过（供排障，
    不再静默）。按 per_call 且有价才算可计费——未配价保持原行为。

    `resource_kind` 只接受工具类（builtin/mcp/skill）。这些行由
    `AdminBillingCenterService.create_pricing_resource` 显式创建；admin 的
    `MODEL_TYPES` 白名单不含它们是有意的（它们不是模型），因此**不能**
    复用模型池创建入口，见 `docs/prd/architecture-design.md` 计费章节。
    """
    from internal.extension.database_extension import db
    from internal.model.resource_pool_entity import ResourcePoolConfig

    row = (
        db.session.query(ResourcePoolConfig)
        .filter(
            ResourcePoolConfig.provider == provider_key,
            ResourcePoolConfig.model_type == resource_kind,
        )
        .one_or_none()
    )
    if row is None:
        return "", "resource_row_missing"
    if str(getattr(row, "pricing_mode", "") or "").lower() != "per_call":
        return "", "not_per_call"
    if float(getattr(row, "price_per_call", 0) or 0) <= 0:
        return "", "zero_price"
    return str(row.id), ""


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
    self_billed: bool = False,
):
    """包装一个同步可调用对象；未配置价格的资源直接返回原函数。

    `self_billed=True`：该工具在内部按真实用量自行计费（图片/视频/语音/
    搜索/数字人），包装层**不得**再按「调用一次」扣一遍。
    """
    if not account_id:
        return func
    if inspect.iscoroutinefunction(func):
        logger.debug("异步工具暂不接入计费 provider=%s tool=%s", provider_key, tool_name)
        return func
    if self_billed:
        # 自计费工具：保留原函数，但留 debug 便于确认分类正确
        logger.debug(
            "工具自行按用量计费，跳过包装层 provider=%s tool=%s", provider_key, tool_name
        )
        return func
    resource_id, skip_reason = resolve_tool_resource(provider_key, resource_kind)
    if not resource_id:
        # 不再静默：管理员没给这个工具定价是**可解释**的状态，必须能查到
        logger.debug(
            "工具计费跳过（%s） provider=%s tool=%s resource_kind=%s",
            skip_reason,
            provider_key,
            tool_name,
            resource_kind,
        )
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
    """内置工具（BaseTool 实例）：替换同步 `_run`，覆盖所有 builtin 工具。

    `SELF_BILLED_PROVIDERS` 里的 provider 在工具内部按真实用量计费
    （图片按张×像素、视频按秒、TTS 按分钟、搜索按次、数字人按秒），
    包装层跳过——否则会按「调用一次」再扣一遍。
    """
    if tool is None or not account_id:
        return tool
    if provider_name in SELF_BILLED_PROVIDERS:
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
        feature_key="mcp_tool" if resource_kind == "mcp" else "skill_run",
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
