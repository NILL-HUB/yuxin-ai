"""统一计费内核：所有需要 KEY 的资源（模型 / 媒体 / 搜索 / API 工具 / MCP / CLI / Skill /
内置工具 / 数字人）都经 `charge_resource` 扣费并写同一本账。

设计口径（2026-11-06 用户端形态确认后）：
- 用户端不能创建工具，所有资源都是平台资源，计费对象 = 发起调用的登录账号；
- **成本必记**：即使无账号、特性不计费、金额为 0，也写 `billing_usage_event` 供计费中心看真实支出；
- **收入按开关**：只有 `public_ai_feature_config.billable=True` 且有 account_id 时才扣用户算力；
- `pricing_mode='per_call'` 的单价口径是「元 / billing_unit」（second/image/call...），
  数字人按秒时 quantity=秒数、unit='second'；
- 幂等：调用方尽量传 `idempotency_key`（同一任务同一参数重试只扣一次）；
  未传时用随机 id，保证每次真实调用都计费，绝不复用空 task_id 派生的固定键。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
import time
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

logger = logging.getLogger(__name__)

# 归入「模型计费」分区的资源类型；其余（api_tool/web_search/mcp/cli/skill/builtin）
# 全部归入「API 计费」分区。用户明确要求只分这两个位置。
MODEL_RESOURCE_KINDS = {
    "model",
    "chat",
    "embedding",
    "rerank",
    "multimodal",
    "image_generation",
    "video_generation",
    "tts",
    "asr",
    "ocr",
    "visual_embedding",
    "digital_human",
}


def billing_group(resource_kind: str | None) -> str:
    """资源类型 → 计费分区（model / api）。"""
    return "model" if str(resource_kind or "").strip().lower() in MODEL_RESOURCE_KINDS else "api"


def _session():
    from internal.extension.database_extension import db

    return db.session


# feature_billable 的进程内缓存：LLM 层记账在每次真实调用后都会查一次开关，
# 热路径（agent 每轮 LLM）不能每轮打一次 DB。60s TTL 保证「配置改了就生效」
# （管理员改 billable 后最多 1 分钟内全量生效），也避免多 worker 之间的长延迟。
_FEATURE_BILLABLE_CACHE: dict[str, tuple[float, bool]] = {}
_FEATURE_BILLABLE_TTL_SECONDS = 60.0


def clear_feature_billable_cache() -> None:
    """清空 billable 缓存（测试/管理员改配置后需要立即生效时调用）。"""
    _FEATURE_BILLABLE_CACHE.clear()


def feature_billable(feature_key: str) -> bool:
    """特性是否向用户计费（admin 公共 AI 配置的 billable 开关）；缺行默认不计费。

    唯一判据（2026-12-14「记账上移到 LLM 层」）：所有记账入口都只问这里，
    不维护第二份计费名单。结果带 60s 进程缓存（见上方说明）。
    """
    from internal.model.public_ai_feature_config import PublicAIFeatureConfig

    key = str(feature_key or "")
    now = time.monotonic()
    cached = _FEATURE_BILLABLE_CACHE.get(key)
    if cached is not None and now - cached[0] < _FEATURE_BILLABLE_TTL_SECONDS:
        return cached[1]

    try:
        row = (
            _session()
            .query(PublicAIFeatureConfig)
            .filter(PublicAIFeatureConfig.feature_key == key)
            .one_or_none()
        )
    except Exception:
        logger.warning("读取公共 AI 特性开关失败 feature=%s", feature_key, exc_info=True)
        # 读取失败不进缓存：下次调用重试，避免把瞬时故障固化成 60s 的「不计费」
        return False
    billable = bool(row.billable) if row is not None else False
    _FEATURE_BILLABLE_CACHE[key] = (now, billable)
    return billable


def _resolve_account_uuid(account_id: UUID | str | None) -> UUID | None:
    if not account_id:
        return None
    if isinstance(account_id, UUID):
        return account_id
    try:
        return UUID(str(account_id))
    except (ValueError, AttributeError, TypeError):
        return None


def _resolve_source_id(idempotency_key: str) -> UUID:
    key = str(idempotency_key or "").strip()
    return uuid5(NAMESPACE_DNS, key) if key else uuid4()


def charge_resource(
    account_id: UUID | str | None,
    *,
    resource_id: str,
    quantity: int = 1,
    unit: str = "",
    source_type: str,
    feature_key: str,
    resource_kind: str = "",
    task_id: str = "",
    idempotency_key: str = "",
    description: str = "",
    tool_name: str = "",
    provider: str = "",
    moment=None,
    fixed_sell_credits: int = 0,
    meter_value: float | None = None,
) -> dict:
    """统一扣费 + 记账入口。

    返回结构（兼容原 charge_search / charge_api_tool 调用方）：
    `{skipped, reason, billing_basis, quantity, unit, cost_credits, margin_credits,
      actual_compute_units, charged_credits, ...}`。

    `fixed_sell_credits > 0` 时按固定算力/次计价（分身等无法挂模型池的资源），
    仍由本函数完成余额扣减与用量事件落库，不引入第二套扣费实现。

    Args:
        quantity: 计量数量（图片张数 / 音频分钟数 / 秒数，按 ``unit`` 口径）
        unit: 计量单位；空时回退模型资源行 ``billing_unit``
        meter_value: **档位判据**（2026-12-02 新增）。与 ``quantity`` 的区别：
            如「出 3 张 4.19M 像素的图」→ ``quantity=3, meter_value=4.19``，
            计价按 4.19 落「P≤4.63M」档，再 × 3 张。
            仅在模型配了 ``resource_config.quantity_tiers`` 时生效；
            不传则回退 ``quantity``（纯按数量分档的场景直接复用）。
    """
    if not str(resource_id or "").strip():
        return {"skipped": True, "reason": "no_resource_pricing"}

    from internal.core.billing.pricing_engine import PricingEngine
    from internal.model.billing import BillingUsageEvent

    session = _session()

    engine = PricingEngine()
    if int(fixed_sell_credits or 0) > 0:
        plan = engine.plan_fixed_credits(
            sell_credits=int(fixed_sell_credits),
            quantity=max(int(quantity or 1), 1),
            unit=unit or "call",
        )
    else:
        plan = engine.plan_usage(
            str(resource_id),
            input_tokens=0,
            output_tokens=0,
            quantity=max(int(quantity or 1), 1),
            unit=unit,
            moment=moment,
            meter_value=meter_value,
        )
    if plan.sell_credits <= 0 and plan.cost_credits <= 0:
        return {
            "skipped": True,
            "reason": "zero_units",
            "billing_basis": plan.billing_basis,
            "quantity": plan.quantity,
            "unit": plan.unit,
        }

    account_uuid = _resolve_account_uuid(account_id)
    # 与 feature LLM 记账同一口径：平台触发（trigger_kind=platform）绝不扣用户；
    # 调用方未传账号时从当前归因上下文补齐；事件 task_id 缺省挂在消息/活动 id 上。
    try:
        from internal.service.model_failover_context import (
            TRIGGER_PLATFORM,
            get_model_failover_context,
            normalize_trigger_kind,
        )

        ctx = get_model_failover_context()
        if ctx is not None:
            if normalize_trigger_kind(getattr(ctx, "trigger_kind", None)) == TRIGGER_PLATFORM:
                account_uuid = None
            elif account_uuid is None:
                account_uuid = _resolve_account_uuid(getattr(ctx, "account_id", None))
            if not str(task_id or "").strip():
                task_id = str(getattr(ctx, "attribution_id", "") or "")
    except Exception:
        logger.debug("读取 charge_resource 归因上下文失败（忽略）", exc_info=True)
    billable = feature_billable(feature_key)
    should_charge = bool(account_uuid and billable and plan.sell_credits > 0)

    result: dict[str, Any] = {
        "skipped": not should_charge,
        "reason": "" if should_charge else ("no_account" if not account_uuid else "system_borne"),
        "billing_basis": plan.billing_basis,
        "quantity": plan.quantity,
        "unit": plan.unit,
        "cost_credits": plan.cost_credits,
        "margin_credits": plan.margin_credits,
        "actual_compute_units": 0,
        "charged_credits": 0,
    }

    try:
        if should_charge:
            from internal.service.credit_service import CreditService

            credit_service = CreditService(pricing_engine=engine)
            consumed = credit_service.consume_units(
                account_uuid,
                _resolve_source_id(idempotency_key),
                compute_units=plan.sell_credits,
                description=description or f"资源调用（{provider or resource_kind or resource_id}）",
                source="feature",
            )
            result.update(consumed)
            result["skipped"] = False
            result["reason"] = ""
            result["actual_compute_units"] = int(
                consumed.get("actual_compute_units")
                or (abs(int(consumed.get("amount") or 0)) if consumed.get("amount") else 0)
            )
            result["charged_credits"] = result["actual_compute_units"]
            # 保持旧调用方读取的字段顺序语义
            result["billing_basis"] = plan.billing_basis
            result["quantity"] = plan.quantity
            result["unit"] = plan.unit
            result["cost_credits"] = plan.cost_credits
            result["margin_credits"] = plan.margin_credits

        # 成本必记：无论是否扣用户，都写一条用量事件（account 为空即系统承担）
        now = datetime.now(UTC).replace(tzinfo=None)
        session.add(
            BillingUsageEvent(
                id=uuid4(),
                created_at=now,
                task_id=str(task_id or ""),
                model_id=str(resource_id),
                account_id=account_uuid,
                resource_id=str(resource_id),
                resource_kind=str(resource_kind or "")[:32],
                tool_name=str(tool_name or "")[:128],
                source_type=str(source_type or ""),
                billing_basis=plan.billing_basis,
                quantity=plan.quantity,
                unit=plan.unit,
                is_estimated=False,
                estimated_credits=plan.sell_credits,
                actual_credits=int(result.get("actual_compute_units") or 0),
                cost_credits=plan.cost_credits,
                moment=moment or now,
            )
        )
        session.commit()
    except Exception:
        session.rollback()
        logger.warning(
            "统一计费失败 resource_id=%s source_type=%s task_id=%s",
            resource_id,
            source_type,
            task_id,
            exc_info=True,
        )
        return {"skipped": True, "reason": "billing_error", "billing_basis": plan.billing_basis}

    logger.info(
        "charge_resource resource_id=%s kind=%s qty=%d unit=%s sell=%d cost=%d "
        "charged=%d account=%s source=%s",
        resource_id,
        resource_kind,
        plan.quantity,
        plan.unit,
        plan.sell_credits,
        plan.cost_credits,
        result.get("actual_compute_units", 0),
        account_uuid,
        source_type,
    )
    return result


def estimate_charge(
    *,
    resource_id: str,
    quantity: int,
    unit: str = "",
) -> dict:
    """只估价不扣费（异步任务预扣前调算力、展示预估消耗）。"""
    from internal.core.billing.pricing_engine import PricingEngine
    from internal.model.resource_pool_entity import ResourcePoolConfig

    session = _session()
    resource = (
        session.query(ResourcePoolConfig)
        .filter(ResourcePoolConfig.id == str(resource_id))
        .one_or_none()
    )
    if resource is None:
        return {"skipped": True, "reason": "resource_not_found"}
    plan = PricingEngine().plan_usage(
        str(resource_id),
        input_tokens=0,
        output_tokens=0,
        quantity=max(int(quantity or 1), 1),
        unit=unit,
    )
    return {
        "skipped": False,
        "sell_credits": plan.sell_credits,
        "cost_credits": plan.cost_credits,
        "quantity": plan.quantity,
        "unit": plan.unit,
        "billing_basis": plan.billing_basis,
        "price_dec": str(
            Decimal(str(getattr(resource, "price_per_call", 0) or 0))
        ),
    }
