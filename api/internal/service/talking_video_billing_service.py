"""数字人口播按秒计费：提交预扣 + 完成后按真实时长结算。

为什么要预扣：口播视频是异步任务（Celery），工具层「提交即返回」。若只在完成后扣，
用户可以在余额不足时无限提交任务（白嫖）；因此在提交前按文稿估算秒数预扣，
完成后按 `TalkingVideoResult.duration_sec` 多退少补，失败全额退回。

计费资源：一条统一资源行（provider='talking_video'，model_type='digital_human'，
billing_unit='second'），售价/成本由 admin 在「模型池 → 资源定价」维护；
不区分小狐狸/百炼通道，避免用户侧出现两套价格。
"""

from __future__ import annotations

import logging
import math
import re
from datetime import UTC, datetime
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

logger = logging.getLogger(__name__)

DIGITAL_HUMAN_FEATURE_KEY = "digital_human"
DIGITAL_HUMAN_RESOURCE_PROVIDER = "talking_video"
DIGITAL_HUMAN_MODEL_NAME = "digital-human"
DIGITAL_HUMAN_SOURCE = "digital_human"
# 中文口播语速约 4 字/秒；额外 +2 秒覆盖停顿与片头片尾。
_CHARS_PER_SECOND = 4.0
_ESTIMATE_PADDING_SECONDS = 2


def _session():
    from internal.extension.database_extension import db

    return db.session


def ensure_digital_human_resource():
    """启动幂等 seed：数字人资源行（价格 0，待 admin 定价）。"""
    from internal.model.resource_pool_entity import ResourcePoolConfig

    session = _session()
    try:
        row = (
            session.query(ResourcePoolConfig)
            .filter(
                ResourcePoolConfig.provider == DIGITAL_HUMAN_RESOURCE_PROVIDER,
                ResourcePoolConfig.model_type == "digital_human",
            )
            .one_or_none()
        )
        if row is not None:
            return row
        row = ResourcePoolConfig(
            id=uuid4(),
            provider=DIGITAL_HUMAN_RESOURCE_PROVIDER,
            model_name=DIGITAL_HUMAN_MODEL_NAME,
            display_name="数字人口播（按秒）",
            model_type="digital_human",
            scope="platform",
            account_id=None,
            pricing_mode="per_call",
            billing_unit="second",
            status="active",
            max_input_tokens=0,
            max_output_tokens=0,
            capabilities=[],
        )
        session.add(row)
        session.commit()
        logger.info("数字人计费资源已创建 id=%s", row.id)
        return row
    except Exception:
        session.rollback()
        logger.warning("数字人计费资源 seed 失败", exc_info=True)
        return None


def _resource():
    from internal.model.resource_pool_entity import ResourcePoolConfig

    return (
        _session()
        .query(ResourcePoolConfig)
        .filter(
            ResourcePoolConfig.provider == DIGITAL_HUMAN_RESOURCE_PROVIDER,
            ResourcePoolConfig.model_type == "digital_human",
        )
        .one_or_none()
    )


def estimate_seconds(script: str) -> int:
    chars = len(re.sub(r"\s+", "", str(script or "")))
    return max(1, math.ceil(chars / _CHARS_PER_SECOND) + _ESTIMATE_PADDING_SECONDS)


def _plan(resource_id: str, seconds: int):
    from internal.core.billing.pricing_engine import PricingEngine

    return PricingEngine().plan_usage(
        resource_id, input_tokens=0, output_tokens=0, quantity=max(int(seconds), 1),
        unit="second",
    )


def _account_uuid(account_id) -> UUID | None:
    if not account_id:
        return None
    if isinstance(account_id, UUID):
        return account_id
    try:
        return UUID(str(account_id))
    except (ValueError, AttributeError, TypeError):
        return None


def precharge(account_id, *, task_id: str, script: str) -> dict:
    """提交前预扣。返回 `{allowed, resource_id, seconds, precharged_credits, reason}`。

    无资源行 / 价格为 0 / 特性不计费 → 放行但不扣（仍允许使用）。
    余额不足 → 退回已扣部分并拒单（allowed=False）。
    """
    from internal.service.credit_service import CreditService
    from internal.service.resource_billing_service import feature_billable

    account_uuid = _account_uuid(account_id)
    resource = _resource()
    seconds = estimate_seconds(script)
    if resource is None:
        return {"allowed": True, "skipped": "no_resource", "seconds": seconds}
    resource_id = str(resource.id)
    plan = _plan(resource_id, seconds)
    if plan.sell_credits <= 0:
        return {
            "allowed": True,
            "skipped": "zero_price",
            "resource_id": resource_id,
            "seconds": seconds,
            "precharged_credits": 0,
        }
    if not account_uuid or not feature_billable(DIGITAL_HUMAN_FEATURE_KEY):
        return {
            "allowed": True,
            "skipped": "system_borne" if account_uuid else "no_account",
            "resource_id": resource_id,
            "seconds": seconds,
            "precharged_credits": 0,
        }

    credit_service = CreditService()
    result = credit_service.consume_units(
        account_uuid,
        uuid5(NAMESPACE_DNS, f"{task_id}:digital_human:precharge"),
        compute_units=plan.sell_credits,
        description=f"口播视频预扣（约 {seconds} 秒）",
        source="feature",
    )
    charged = int(
        result.get("actual_compute_units")
        or (abs(int(result.get("amount") or 0)) if result.get("amount") else 0)
    )
    if result.get("insufficient") and charged < plan.sell_credits:
        if charged > 0:
            credit_service.adjust_credits(
                account_uuid,
                diff_credits=-charged,
                source="talking_video_precharge_refund",
                # CreditTransaction.source_id 是 UUID 列：不能直接传业务字符串 task_id
                # （会触发 invalid input syntax for uuid，并让整个 session 进入 aborted）。
                source_id=uuid5(NAMESPACE_DNS, f"{task_id}:digital_human:precharge_refund"),
                description="算力不足，退回口播视频预扣",
            )
        return {
            "allowed": False,
            "reason": "insufficient_credits",
            "resource_id": resource_id,
            "seconds": seconds,
            "precharged_credits": 0,
        }
    return {
        "allowed": True,
        "resource_id": resource_id,
        "seconds": seconds,
        "precharged_credits": charged or plan.sell_credits,
        "cost_credits": plan.cost_credits,
        "unit": plan.unit,
    }


def settle(
    account_id,
    *,
    task_id: str,
    ok: bool,
    duration_sec: float,
    resource_id: str = "",
    precharged_credits: int = 0,
) -> dict:
    """任务完成后结算：按真实时长补差/退款，并写一条计费事件（幂等）。"""
    from internal.model.billing import BillingUsageEvent
    from internal.model.resource_pool_entity import ResourcePoolConfig
    from internal.service.credit_service import CreditService

    session = _session()
    # 调用方（Celery 任务）可能仍持有生成前的长事务；先释放，避免结算写
    # account/credit_account 时锁等待触发 statement timeout（2026-11-13 实测）。
    try:
        session.rollback()
    except Exception:
        pass
    existing = (
        session.query(BillingUsageEvent)
        .filter(
            BillingUsageEvent.task_id == str(task_id or ""),
            BillingUsageEvent.source_type == DIGITAL_HUMAN_SOURCE,
        )
        .first()
    )
    if existing is not None:
        return {"skipped": True, "reason": "already_settled"}

    account_uuid = _account_uuid(account_id)
    resource = (
        session.query(ResourcePoolConfig)
        .filter_by(id=resource_id)
        .one_or_none()
        if resource_id
        else _resource()
    )
    if resource is None:
        return {"skipped": True, "reason": "no_resource"}
    resource_id = str(resource.id)
    actual_seconds = max(int(math.ceil(float(duration_sec or 0))), 0) if ok else 0
    plan = _plan(resource_id, max(actual_seconds, 1)) if ok else None
    actual_credits = plan.sell_credits if plan is not None else 0
    cost_credits = plan.cost_credits if plan is not None else 0

    diff = actual_credits - max(int(precharged_credits or 0), 0)
    if account_uuid and diff != 0:
        try:
            CreditService().adjust_credits(
                account_uuid,
                diff_credits=diff,
                source="talking_video_settlement",
                source_id=uuid5(NAMESPACE_DNS, f"{task_id}:digital_human:settle"),
                description=(
                    f"口播视频结算（实际 {actual_seconds} 秒）"
                    if ok
                    else "口播视频失败，退回预扣"
                ),
            )
        except Exception:
            # 补差失败必须回滚，否则 session 进入 aborted，后续事件写入全部失败。
            session.rollback()
            logger.warning("口播视频结算补差失败 task_id=%s", task_id, exc_info=True)

    try:
        session.add(
            BillingUsageEvent(
                id=uuid4(),
                created_at=datetime.now(UTC).replace(tzinfo=None),
                task_id=str(task_id or ""),
                model_id=resource_id,
                account_id=account_uuid,
                resource_id=resource_id,
                resource_kind="digital_human",
                tool_name="create_talking_video",
                source_type=DIGITAL_HUMAN_SOURCE,
                billing_basis="per_call",
                quantity=actual_seconds,
                unit="second",
                is_estimated=False,
                estimated_credits=actual_credits,
                actual_credits=actual_credits,
                cost_credits=cost_credits,
                moment=datetime.now(UTC).replace(tzinfo=None),
            )
        )
        session.commit()
    except Exception:
        session.rollback()
        logger.warning("口播视频计费事件写入失败 task_id=%s", task_id, exc_info=True)
        return {"settled": False, "reason": "event_write_failed"}

    return {
        "settled": True,
        "seconds": actual_seconds,
        "actual_credits": actual_credits,
        "cost_credits": cost_credits,
        "diff_credits": diff,
        "ok": ok,
    }


def already_settled(task_id: str, *, session=None) -> bool:
    """该 task 是否已有结算事件（幂等键：`billing_usage_event(task_id, digital_human)`）。

    用于 Celery 任务 `acks_late=True` 后的重复投递保护：消息重投时若已结算，
    直接跳过，避免重复调用供应商生成（重复成本）与重复回填产物。
    """
    from internal.model.billing import BillingUsageEvent

    if not str(task_id or "").strip():
        return False
    session = session or _session()
    try:
        return (
            session.query(BillingUsageEvent)
            .filter(
                BillingUsageEvent.task_id == str(task_id),
                BillingUsageEvent.source_type == DIGITAL_HUMAN_SOURCE,
            )
            .first()
            is not None
        )
    except Exception:  # noqa: BLE001 - 查询失败按未结算处理（不阻止正常执行）
        return False
