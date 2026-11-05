"""API 工具按次计费（用户承担）。

与 `search_provider_service.charge_search` 同一模型：PricingEngine 按次分支 →
CreditService.consume_units → billing_usage_event(source_type='api_tool')。
幂等键 = uuid5(task_id:api_tool:provider:tool:params_digest)，同一任务内重复调用
（含 Agent 重试）只扣一次；无 account / 特性不可计费 / 无定价行时跳过。
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5, NAMESPACE_DNS

logger = logging.getLogger(__name__)

API_TOOL_FEATURE_KEY = "api_tool"
API_TOOL_USAGE_SOURCE = "api_tool"
API_TOOL_CONSUME_DESCRIPTION = "API 工具调用"


def _session():
    from internal.extension.database_extension import db

    return db.session


def feature_billable() -> bool:
    """API 工具调用是否由用户承担（admin 公共 AI 配置的 billable 开关）。"""
    try:
        from internal.model.public_ai_feature_config import PublicAIFeatureConfig

        row = (
            _session()
            .query(PublicAIFeatureConfig)
            .filter(PublicAIFeatureConfig.feature_key == API_TOOL_FEATURE_KEY)
            .one_or_none()
        )
    except Exception:
        return False
    return bool(row.billable) if row is not None else False


def charge_api_tool(
    account_id: UUID | str | None,
    *,
    model_id: str,
    task_id: str,
    provider: str,
    tool_name: str,
    params_digest: str = "",
) -> dict:
    """按次计费：成功调用后触发；失败/无定价/无账号时跳过。"""
    if not account_id:
        return {"skipped": True, "reason": "no_account"}
    if not model_id:
        return {"skipped": True, "reason": "no_resource_pricing"}
    if not feature_billable():
        return {"skipped": True, "reason": "system_borne"}

    from internal.core.billing.pricing_engine import PricingEngine
    from internal.service.credit_service import CreditService

    engine = PricingEngine()
    plan = engine.plan_usage(model_id, input_tokens=0, output_tokens=0, quantity=1)
    if plan.sell_credits <= 0:
        return {"skipped": True, "reason": "zero_units", "billing_basis": plan.billing_basis}

    digest = params_digest or hashlib.sha1(
        f"{provider}:{tool_name}".encode("utf-8")
    ).hexdigest()[:16]
    source_id = uuid5(
        NAMESPACE_DNS, f"{task_id}:api_tool:{provider}:{tool_name}:{digest}"
    )
    try:
        account_uuid = account_id if isinstance(account_id, UUID) else UUID(str(account_id))
    except (ValueError, AttributeError, TypeError):
        return {"skipped": True, "reason": "invalid_account"}

    service = CreditService(pricing_engine=engine)
    result = service.consume_units(
        account_uuid,
        source_id,
        compute_units=plan.sell_credits,
        description=f"{API_TOOL_CONSUME_DESCRIPTION}（{provider}）",
        source="feature",
    )
    result["billing_basis"] = plan.billing_basis
    result["quantity"] = plan.quantity
    result["unit"] = plan.unit
    result["cost_credits"] = plan.cost_credits
    result["margin_credits"] = plan.margin_credits
    _record_usage_event(
        task_id=task_id,
        model_id=model_id,
        plan=plan,
        charged_credits=result.get("actual_compute_units"),
    )
    return result


def _record_usage_event(*, task_id: str, model_id: str, plan, charged_credits) -> None:
    """按次对账事件：source_type='api_tool'，与模型调用共用 billing_usage_event。"""
    from internal.model.billing import BillingUsageEvent

    now = datetime.now(UTC).replace(tzinfo=None)
    try:
        _session().add(
            BillingUsageEvent(
                id=uuid4(),
                created_at=now,
                task_id=str(task_id or ""),
                model_id=str(model_id),
                source_type=API_TOOL_USAGE_SOURCE,
                billing_basis=plan.billing_basis,
                quantity=plan.quantity,
                unit=plan.unit,
                is_estimated=False,
                estimated_credits=plan.sell_credits,
                actual_credits=int(charged_credits or 0),
                cost_credits=plan.cost_credits,
                moment=now,
            )
        )
        _session().commit()
    except Exception:
        _session().rollback()
        logger.warning("API 工具对账事件写入失败 task_id=%s", task_id, exc_info=True)
