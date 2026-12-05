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
from uuid import UUID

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
#
# ## 成本口径（易踩坑，2026-12-05 实测核对）
#
# 这里写的是**单次成本**（元），不是「千次价格」。换算时别把币种/单位搞混：
#
# | provider | 官方报价 | 折合元/次 | 折合元/千次 |
# |---|---|---|---|
# | bocha | ¥3.6/千次（seed 历史值） | **0.0036** | 3.6 |
# | deepseek | $0.75/千次（≈¥5.4 @7.2） | **0.0054** | 5.4 |
# | brave | $0.005/次 | 0.005 | 5.0 |
# | tavily | $0.0105/次 | 0.0105 | 10.5 |
# | serpapi | $0.036/次 | 0.036 | 36 |
#
# ⚠️ **DeepSeek 比博查贵**（5.4 vs 3.6 元/千次）。曾被误认为「DeepSeek 5 元
# 比博查 36 元便宜」——那个 36 是 **serpapi** 的价格，博查是 3.6。
# 接入 DeepSeek 的理由是**质量**（rerank_score + authority + 长 summary），
# 不是价格。定价时别把成本写低，否则毛利核算是假的。
SEARCH_PROVIDER_SEEDS: tuple[tuple[str, str, str, str], ...] = (
    ("deepseek", "DeepSeek 搜索", "4.5", "0.0054"),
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


def resolve_key(provider: str, resource_kind: str | None = None) -> tuple[str, str]:
    """KEY 池取该 provider 的 API key：active、未超额（tenant_quota），余额升序轮换。

    返回 (key_id, 明文密钥)；无可用 key 返回 ("", "")。
    解密经 admin_model_pool_service.decrypt_key_value（Fernet，与模型 KEY 同一体系）。

    ## `resource_kind`（2026-12-05 加）

    同一 provider 可能有多条不同类型的 KEY（如 `deepseek` 既有 `chat` 的
    模型 KEY，也有 `web_search` 的搜索 KEY）。不区分类型会取错：
    模型 KEY 的失败计数/额度会累加进搜索的熔断统计。

    搜索链路传 `"web_search"`。**向后兼容**：不传时行为不变
    （历史调用方按 provider 取第一把可用 key）。
    """
    from internal.model.model_pool_entity import ModelKeyConfig
    from internal.service.admin_model_pool_service import decrypt_key_value

    query = _session().query(ModelKeyConfig).filter(
        ModelKeyConfig.provider == provider,
        ModelKeyConfig.status == "active",
        (ModelKeyConfig.tenant_quota <= 0)
        | (ModelKeyConfig.used_credits < ModelKeyConfig.tenant_quota),
    )
    if resource_kind:
        query = query.filter(ModelKeyConfig.resource_kind == resource_kind)
    key = query.order_by(
        ModelKeyConfig.used_credits.asc(), ModelKeyConfig.created_at.asc()
    ).first()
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
    from internal.service.resource_billing_service import feature_billable as _feature_billable

    return _feature_billable(SEARCH_FEATURE_KEY)


def charge_search(
    account_id: UUID | str | None,
    *,
    model_id: str,
    task_id: str,
    provider: str,
    query: str,
) -> dict:
    """按次计费（用户承担）：统一内核 `charge_resource`。

    只在搜索**返回非空结果**后由调用方触发（零结果/失败不计费）。
    幂等键 = task_id:search:provider:sha1(query) —— 同一任务内重复同一查询
    （含 Agent 重试）只扣一次；无账号/特性不计费时仍记成本（系统承担）。
    """
    from internal.service.resource_billing_service import charge_resource

    digest = hashlib.sha1(str(query or "").encode("utf-8")).hexdigest()[:16]
    return charge_resource(
        account_id,
        resource_id=model_id,
        quantity=1,
        source_type=SEARCH_USAGE_SOURCE,
        feature_key=SEARCH_FEATURE_KEY,
        resource_kind=SEARCH_USAGE_SOURCE,
        task_id=task_id,
        idempotency_key=f"{task_id}:search:{provider}:{digest}",
        description=f"{SEARCH_CONSUME_DESCRIPTION}（{provider}）",
        tool_name="web_search",
        provider=provider,
    )

