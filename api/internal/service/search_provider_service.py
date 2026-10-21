"""搜索供应商服务：模型池行的 seed/读取、KEY 池取 key、按次计费。

分层（方案见 docs/superpowers/plans/2026-10-10-search-provider-federation.md §11.3）：
- **配置层**（本服务读写）：`model_pool_config`（`model_type='web_search'`）承载供应商
  开关/优先级（质量映射）/按次价格；`model_key_config`（KEY 池）承载凭证、免费额度
  （`tenant_quota`）、熔断（`failure_count`/`circuit_open`）；
- **执行层**（代码）：`web_search.SEARCH_PROVIDER_ADAPTERS` 的 HTTP 适配器；
- **计费**（用户承担）：PricingEngine 按次分支 → `CreditService.consume_units`，
  受 `public_ai_feature_config.billable`（feature_key='web_search'）开关控制。
"""
from __future__ import annotations

import hashlib
import logging
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

logger = logging.getLogger(__name__)

# 供应商行的统一 model_name（与 provider 组合构成幂等键）
SEARCH_MODEL_NAME = "web-search"
# 统一售价（元/次）：用户侧不感知后端用哪家搜索。算力粒度 1 算力 = 0.01 元，
# 定价 0.02 元 → 2 算力，与博查成本（0.0036 元 → 1 算力）留出可见毛利。
SEARCH_SELL_PRICE_PER_CALL = "0.020000"
# 搜索特性的 feature_key（billable 开关挂 public_ai_feature_config）
SEARCH_FEATURE_KEY = "web_search"
# 用量事件来源标识（billing_usage_event.source_type，供对账/毛利按能力聚合）
SEARCH_USAGE_SOURCE = "web_search"
# 流水描述
SEARCH_CONSUME_DESCRIPTION = "网页搜索"

# 供应商 seed：(provider, display_name, quality_tier, cost_per_call 元/次)
# priority = int(quality_tier × 10)；成本仅用于毛利/对账（售价统一）。
SEARCH_PROVIDER_SEEDS: tuple[tuple[str, str, str, str], ...] = (
    ("bocha", "博查网页搜索", "5.0", "0.0036"),
    ("tavily", "Tavily 搜索", "3.5", "0.0105"),
    ("serpapi", "SerpAPI 搜索", "3.5", "0.036"),
    ("exa", "Exa 搜索", "3.0", "0.020"),
    ("brave", "Brave 搜索", "3.0", "0.005"),
    ("ddgs", "DuckDuckGo 搜索", "2.0", "0"),
)


def _session():
    from internal.extension.database_extension import db

    return db.session


def ensure_provider_rows() -> int:
    """启动幂等补齐搜索供应商行（已存在则跳过）；返回新增条数。

    对齐 StorageConfigService.ensure_default_config 范式（app.py 的 ensure 序列调用）。
    只补不删：供应商下线时须显式删除行（或置 status='disabled'）。
    """
    from internal.model.model_pool_entity import ModelPoolConfig

    session = _session()
    inserted = 0
    for provider, display_name, quality, cost in SEARCH_PROVIDER_SEEDS:
        exists = (
            session.query(ModelPoolConfig)
            .filter(
                ModelPoolConfig.provider == provider,
                ModelPoolConfig.model_name == SEARCH_MODEL_NAME,
            )
            .one_or_none()
        )
        if exists is not None:
            continue
        session.add(
            ModelPoolConfig(
                provider=provider,
                model_name=SEARCH_MODEL_NAME,
                display_name=display_name,
                description="网页搜索供应商（按次计价；执行适配器见 web_search 注册表）",
                tier="0",
                capabilities=[],
                model_type="web_search",
                status="active",
                priority=int(Decimal(quality) * 10),
                price_per_call=Decimal(SEARCH_SELL_PRICE_PER_CALL),
                cost_per_call=Decimal(cost or "0"),
                pricing_mode="per_call",
                max_tokens=0,
                max_input_tokens=0,
                max_output_tokens=0,
            )
        )
        inserted += 1
    if inserted:
        session.commit()
        logger.info("search_provider_service: 补齐 %d 个搜索供应商行", inserted)
    return inserted


def list_candidates() -> list[dict[str, Any]]:
    """可用搜索供应商候选：模型池 active 行（按 priority 降序）∩ 有执行适配器。

    返回 [{"row": ModelPoolConfig, "adapter": SearchProviderAdapter}, ...]；
    适配器缺失的 provider（数据残留/未实装）跳过并告警。
    """
    from internal.core.tools.builtin_tools.providers.web_tools.web_search import (
        SEARCH_PROVIDER_ADAPTERS,
    )
    from internal.model.model_pool_entity import ModelPoolConfig

    rows = (
        _session()
        .query(ModelPoolConfig)
        .filter(
            ModelPoolConfig.model_type == "web_search",
            ModelPoolConfig.status == "active",
        )
        .order_by(ModelPoolConfig.priority.desc(), ModelPoolConfig.created_at.asc())
        .all()
    )
    candidates: list[dict[str, Any]] = []
    for row in rows:
        adapter = SEARCH_PROVIDER_ADAPTERS.get(row.provider)
        if adapter is None:
            logger.warning("搜索供应商 %s 无执行适配器（未实装/已下线），已跳过", row.provider)
            continue
        candidates.append({"row": row, "adapter": adapter})
    return candidates


def resolve_key(provider: str) -> tuple[str, str]:
    """KEY 池取该 provider 的 API key：active、未超额（tenant_quota），余额升序轮换。

    返回 (key_id, 明文密钥)；无可用 key 返回 ("", "")。
    解密经 admin_model_pool_service.decrypt_key_value（Fernet，与模型 KEY 同一体系）。
    """
    from internal.model.model_pool_entity import ModelKeyConfig
    from internal.service.admin_model_pool_service import decrypt_key_value

    key = (
        _session()
        .query(ModelKeyConfig)
        .filter(
            ModelKeyConfig.provider == provider,
            ModelKeyConfig.status == "active",
            (ModelKeyConfig.tenant_quota <= 0)
            | (ModelKeyConfig.used_credits < ModelKeyConfig.tenant_quota),
        )
        .order_by(ModelKeyConfig.used_credits.asc(), ModelKeyConfig.created_at.asc())
        .first()
    )
    if key is None:
        return "", ""
    return str(key.id), decrypt_key_value(key.key_value_encrypted)


def record_key_success(key_id: str) -> None:
    """KEY 用量记账（best-effort）：该 key 的 used_credits 递增 1。

    免费额度（tenant_quota）为总量口径；超限后 key 自动不再被选中（见 resolve_key）。
    """
    if not key_id:
        return
    from internal.model.model_pool_entity import ModelKeyConfig

    try:
        key = _session().get(ModelKeyConfig, _as_uuid(key_id))
        if key is None:
            return
        key.used_credits = Decimal(str(key.used_credits or 0)) + Decimal("1")
        if Decimal(str(key.tenant_quota or 0)) > 0 and key.used_credits >= Decimal(str(key.tenant_quota)):
            key.status = "disabled"
        _session().commit()
    except Exception:
        _session().rollback()
        logger.warning("搜索 KEY 用量记账失败 key_id=%s", key_id, exc_info=True)


def record_key_failure(key_id: str) -> None:
    """KEY 失败记账（best-effort）：该 key 的 failure_count 递增（熔断语义由 KEY 池承担）。"""
    if not key_id:
        return
    from internal.model.model_pool_entity import ModelKeyConfig

    try:
        key = _session().get(ModelKeyConfig, _as_uuid(key_id))
        if key is None:
            return
        key.failure_count = int(key.failure_count or 0) + 1
        _session().commit()
    except Exception:
        _session().rollback()
        logger.warning("搜索 KEY 失败记账失败 key_id=%s", key_id, exc_info=True)


def _as_uuid(value: Any) -> UUID:
    """把 key_id 还原为 UUID（SQLAlchemy UUID 列的类型适配需要 UUID 对象，
    字符串直比在 sqlite 存储格式下匹配不到）。"""
    if isinstance(value, UUID):
        return value
    return UUID(str(value))


def feature_billable() -> bool:
    """搜索特性是否计费（PublicAIFeatureConfig.billable）；缺行时默认不计费。"""
    from internal.model.public_ai_feature_config import PublicAIFeatureConfig

    try:
        row = (
            _session()
            .query(PublicAIFeatureConfig)
            .filter(PublicAIFeatureConfig.feature_key == SEARCH_FEATURE_KEY)
            .one_or_none()
        )
    except Exception:
        return False
    return bool(row.billable) if row is not None else False


def charge_search(
    account_id: UUID | str | None,
    *,
    model_id: str,
    task_id: str,
    provider: str,
    query: str,
) -> dict:
    """按次计费（用户承担）：PricingEngine 按次分支 → CreditService.consume_units。

    只在搜索**返回非空结果**后由调用方触发（零结果/失败不计费）。
    幂等键 = uuid5(task_id:search:provider:sha1(query)) —— 同一任务内重复同一查询
    （含 Agent 重试）只扣一次。account_id 为空或特性 billable=False 时不扣费。
    """
    if not account_id:
        return {"skipped": True, "reason": "no_account"}
    if not feature_billable():
        return {"skipped": True, "reason": "system_borne"}

    from internal.core.billing.pricing_engine import PricingEngine
    from internal.service.credit_service import CreditService

    engine = PricingEngine()
    plan = engine.plan_usage(model_id, input_tokens=0, output_tokens=0, quantity=1)
    if plan.sell_credits <= 0:
        return {"skipped": True, "reason": "zero_units", "billing_basis": plan.billing_basis}

    digest = hashlib.sha1(str(query or "").encode("utf-8")).hexdigest()[:16]
    source_id = uuid5(NAMESPACE_DNS, f"{task_id}:search:{provider}:{digest}")
    try:
        account_uuid = account_id if isinstance(account_id, UUID) else UUID(str(account_id))
    except (ValueError, AttributeError, TypeError):
        return {"skipped": True, "reason": "invalid_account"}
    service = CreditService(pricing_engine=engine)
    result = service.consume_units(
        account_uuid,
        source_id,
        compute_units=plan.sell_credits,
        description=f"{SEARCH_CONSUME_DESCRIPTION}（{provider}）",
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
    """按次对账事件（billing_usage_event）：source_type='web_search'，quantity/unit 记通用计量。

    与模型调用共用同一张对账表，使毛利（estimated − cost）可按能力聚合；
    失败仅告警不影响主流程（扣费与流水已由 CreditTransaction 保障）。
    """
    from datetime import UTC, datetime

    from internal.model.billing import BillingUsageEvent

    now = datetime.now(UTC).replace(tzinfo=None)
    try:
        _session().add(
            BillingUsageEvent(
                # billing.py 各表 id/created_at 统一依赖 pg 服务端默认（uuid_generate_v4 /
                # CURRENT_TIMESTAMP），无 Python 侧默认；此处显式赋值，保证 sqlite（测试）
                # 与 pg（生产）行为一致
                id=uuid4(),
                created_at=now,
                task_id=str(task_id or ""),
                model_id=str(model_id),
                source_type=SEARCH_USAGE_SOURCE,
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
        logger.warning("搜索对账事件写入失败 task_id=%s", task_id, exc_info=True)
