"""搜索端点服务：API 工具域（`api_tool.engine='search'`）的 seed/读取、KEY 池取 key、按次计费。

**2026-12-10 迁移**：搜索从「模型池（`resource_pool_config.model_type='web_search'`）+
公共 AI 配置（`public_ai_feature_config.web_search`）」迁到 **API 工具域**。
搜索是**工具面**能力——每新增一个端点（首个案例：DeepSeek 官方搜索）都应走工具域的
配置池/凭证池/计费池，而不是塞进「AI 功能绑模型」的公共 AI 配置板块。

分层（迁移后）：
- **配置池**：`api_tool_provider`（供应商）+ `api_tool`（端点行：`engine='search'`、
  `adapter_key` 指向适配器、`priority` 决定降级顺序、`enabled` 是端点开关）；
- **凭证池**：`model_key_config`，`provider='api_tool:<tool_id>'`（与其它 API 工具同一套，
  admin 入口 `ApiToolCredentialPanel`），`resource_kind='web_search'` 区分搜索 KEY；
- **计价资源**：`api_tool.resource_id` → `resource_pool_config` 资源行（`price_per_call` /
  `pricing_mode='per_call'`），价格与模型/其它工具共用同一套 `PricingEngine`；
- **计费**：`charge_api_tool`（统一内核 `charge_resource`，`feature_key='api_tool'`）；
- **执行层**：仍是 `web_search.SEARCH_PROVIDER_ADAPTERS` 的专用适配器——响应必须归一化为
  `{title,url,snippet}`，不能交给模型解析各家 JSON。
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
# 搜索特性的计费开关：走 API 工具计费池（原 feature_key='web_search' 已下线，
# 见 public_ai_feature_service._BUILTIN_FEATURES 的移除与该 feature 行的清理迁移）。
SEARCH_FEATURE_KEY = "api_tool"
# 用量事件来源标识（billing_usage_event.source_type，供对账/毛利按能力聚合）
SEARCH_USAGE_SOURCE = "api_tool"
# 流水描述
SEARCH_CONSUME_DESCRIPTION = "网页搜索"
# 搜索端点在 api_tool 里的引擎标识
SEARCH_ENGINE = "search"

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


def ensure_search_tools() -> int:
    """启动幂等补齐搜索端点（**API 工具域**）；返回新增端点数。

    对齐 StorageConfigService.ensure_default_config 范式（app.py 的 ensure 序列调用）。
    对每个 seed 供应商：
    1. 建/取 `api_tool_provider`（按 name）；
    2. 建/取计价资源行 `resource_pool_config(model_type='web_search')`（`api_tool.resource_id` 指向它，
       价格统一 `SEARCH_SELL_PRICE_PER_CALL`，成本仅对账用）；
    3. 建/取 `api_tool(engine='search', adapter_key=<provider>)`；
    4. **KEY 池归属迁移**（一次性、幂等）：`model_key_config` 里 `provider=<供应商名>` 且
       `resource_kind='web_search'` 的行改挂 `api_tool:<tool_id>`。

    端点开关唯一权威是 `api_tool.enabled`（历史语义：deepseek / bocha 为开启端点）。
    只补不删：端点下线时把 `enabled` 置 false，不要删行（保留价格与对账关联）。
    """
    from internal.model.api_tool import ApiTool, ApiToolProvider
    from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig

    session = _session()
    inserted = 0
    for provider, display_name, quality, cost in SEARCH_PROVIDER_SEEDS:
        # 同名 provider 可能因历史重复 seed 出现多行（api_tool_provider.name 无唯一约束）：
        # 取最早一行继续，并在日志里点名，避免 one_or_none 直接抛 MultipleResultsFound
        # 把整个启动 seed 打断（2026-12-10 实测：两行同名 deepseek → 启动即失败）。
        providers = (
            session.query(ApiToolProvider)
            .filter(ApiToolProvider.name == provider)
            .order_by(ApiToolProvider.created_at.asc())
            .all()
        )
        if len(providers) > 1:
            logger.warning(
                "搜索 provider 存在 %d 条同名行（name=%s），沿用最早一行 id=%s",
                len(providers),
                provider,
                providers[0].id,
            )
        tool_provider = providers[0] if providers else None
        if tool_provider is None:
            tool_provider = ApiToolProvider(
                name=provider,
                description=f"{display_name}（搜索端点，engine=search）",
                headers=[],
            )
            session.add(tool_provider)
            session.flush()
        # 计价资源行挂在 **provider** 上（`api_tool_provider.resource_id`）：
        # `api_tool` 自身没有 resource_id 字段（2026-12-10 迁移时确认）。
        resource = (
            session.query(ResourcePoolConfig)
            .filter(
                ResourcePoolConfig.provider == provider,
                ResourcePoolConfig.model_name == SEARCH_MODEL_NAME,
            )
            .one_or_none()
        )
        if resource is None:
            resource = ResourcePoolConfig(
                provider=provider,
                model_name=SEARCH_MODEL_NAME,
                display_name=display_name,
                description="搜索端点计价资源行（api_tool_provider.resource_id 指向它）",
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
            session.add(resource)
            session.flush()
        if str(tool_provider.resource_id or "") != str(resource.id):
            tool_provider.resource_id = str(resource.id)
        tool = (
            session.query(ApiTool)
            .filter(
                ApiTool.provider_id == tool_provider.id,
                ApiTool.engine == SEARCH_ENGINE,
                ApiTool.adapter_key == provider,
            )
            .one_or_none()
        )
        if tool is None:
            tool = ApiTool(
                provider_id=tool_provider.id,
                name=f"web_search_{provider}",
                description=f"{display_name}（web_search 工具的 {provider} 端点）",
                url="",
                method="POST",
                parameters=[],
                engine=SEARCH_ENGINE,
                adapter_key=provider,
                priority=int(Decimal(quality) * 10),
                # 历史语义：deepseek / bocha 是启用端点，其余保留但关闭
                enabled=provider in {"deepseek", "bocha"},
                task_keywords=["搜索", "网页搜索", "查资料", "web_search"],
            )
            session.add(tool)
            session.flush()
            inserted += 1
        # KEY 池归属迁移：搜索 KEY 挂到 api_tool:<tool_id>（幂等）
        session.query(ModelKeyConfig).filter(
            ModelKeyConfig.provider == provider,
            ModelKeyConfig.resource_kind == "web_search",
        ).update({"provider": f"api_tool:{tool.id}"}, synchronize_session=False)
    session.commit()
    if inserted:
        logger.info("search_provider_service: 补齐 %d 个搜索端点（api_tool engine=search）", inserted)
    return inserted


def list_candidates() -> list[dict[str, Any]]:
    """可用搜索端点：`api_tool(engine='search', enabled=True)` ∩ 有适配器，按 priority 降序。

    返回 `[{"tool", "tool_id", "provider_name", "resource_id", "adapter"}, ...]`；
    `adapter_key` 写错/未实装的端点跳过并告警（不猜端点）。
    """
    from internal.core.tools.builtin_tools.providers.web_tools.web_search import (
        SEARCH_PROVIDER_ADAPTERS,
    )
    from internal.model.api_tool import ApiTool, ApiToolProvider

    session = _session()
    tools = (
        session.query(ApiTool)
        .filter(ApiTool.engine == SEARCH_ENGINE, ApiTool.enabled.is_(True))
        .all()
    )
    tools.sort(key=lambda tool: (-int(getattr(tool, "priority", 0) or 0), tool.created_at))
    candidates: list[dict[str, Any]] = []
    for tool in tools:
        adapter_key = str(getattr(tool, "adapter_key", "") or "").strip()
        adapter = SEARCH_PROVIDER_ADAPTERS.get(adapter_key)
        if adapter is None:
            logger.warning(
                "搜索端点 %s 无执行适配器（adapter_key=%s），已跳过", tool.name, adapter_key
            )
            continue
        provider = session.get(ApiToolProvider, tool.provider_id)
        candidates.append(
            {
                "tool": tool,
                "tool_id": str(tool.id),
                "provider_name": str(getattr(provider, "name", "") or adapter_key),
                # 计价资源行在 provider 上（api_tool_provider.resource_id）
                "resource_id": str(getattr(provider, "resource_id", "") or ""),
                "adapter": adapter,
            }
        )
    return candidates


def resolve_key(tool_id: str, resource_kind: str | None = "web_search") -> tuple[str, str]:
    """KEY 池取该搜索端点的 API key：active、未超额（tenant_quota），余额升序轮换。

    迁移后归属键是 **`provider='api_tool:<tool_id>'`**（API 工具凭证池统一形态）；
    `resource_kind='web_search'` 用于区分同工具下的不同用途 KEY。
    返回 (key_id, 明文密钥)；无可用 key 返回 ("", "")。
    解密经 admin_model_pool_service.decrypt_key_value（Fernet，与模型 KEY 同一体系）。
    """
    from internal.model.resource_pool_entity import ModelKeyConfig
    from internal.service.admin_model_pool_service import decrypt_key_value

    normalized = str(tool_id or "").strip()
    if not normalized:
        return "", ""
    session = _session()
    # 先按 resource_kind 精确取（区分同工具下多用途 KEY），再放宽兜底
    # （历史 KEY 可能没写 resource_kind，取不到不应让搜索直接失败）。
    for kind in (resource_kind, None):
        query = session.query(ModelKeyConfig).filter(
            ModelKeyConfig.provider == f"api_tool:{normalized}",
            ModelKeyConfig.status == "active",
            (ModelKeyConfig.tenant_quota <= 0)
            | (ModelKeyConfig.used_credits < ModelKeyConfig.tenant_quota),
        )
        if kind:
            query = query.filter(ModelKeyConfig.resource_kind == kind)
        key = query.order_by(
            ModelKeyConfig.used_credits.asc(), ModelKeyConfig.created_at.asc()
        ).first()
        if key is not None:
            return str(key.id), decrypt_key_value(key.key_value_encrypted)
    return "", ""


def record_key_success(key_id: str) -> None:
    """KEY 用量记账（best-effort）：该 key 的 used_credits 递增 1。

    免费额度（tenant_quota）为总量口径；超限后 key 自动不再被选中（见 resolve_key）。
    """
    if not key_id:
        return
    from internal.model.resource_pool_entity import ModelKeyConfig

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
    from internal.model.resource_pool_entity import ModelKeyConfig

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


def unit_price_of(resource_id: str) -> str:
    """该搜索端点对用户的**单次售价**（元/次，字符串）；查不到返回空串。

    价格唯一来源是资源池行（`resource_pool_config.price_per_call`，pricing_mode='per_call'）。
    工具把它放进返回体，模型才能向用户解释「搜索为什么扣钱、一次多少钱」——
    AB 实测（2026-12-14）用户问「搜资料扣了多少」时模型只让用户自己查账单。
    """
    from uuid import UUID

    from internal.model.model_pool_entity import ResourcePoolConfig

    normalized = str(resource_id or "").strip()
    if not normalized:
        return ""
    try:
        row = _session().get(ResourcePoolConfig, UUID(normalized))
        if row is None:
            return ""
        return str(row.price_per_call or "")
    except Exception:  # noqa: BLE001 - 展示用价格，失败不影响搜索
        logger.info("读取搜索单价失败 resource=%s", normalized, exc_info=True)
        return ""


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
    """按次计费（用户承担）：委托 `charge_api_tool`（统一内核 `charge_resource`）。

    搜索已并入 **API 工具计费池**（`feature_key='api_tool'`）：与其它 API 工具同一本账，
    对账/毛利按 `source_type='api_tool'` 聚合。
    只在搜索**返回非空结果**后由调用方触发（零结果/失败不计费）。
    幂等键含 task_id + 端点 + query 哈希 —— 同一任务内重复同一查询（含 Agent 重试）
    只扣一次；无账号/特性不计费时仍记成本（系统承担）。
    """
    from internal.service.api_tool_billing_service import charge_api_tool

    digest = hashlib.sha1(str(query or "").encode("utf-8")).hexdigest()[:16]
    return charge_api_tool(
        account_id,
        model_id=model_id,
        task_id=task_id,
        provider=str(provider or ""),
        tool_name="web_search",
        params_digest=f"search:{provider}:{digest}",
        # 账单可读：用户看到「网页搜索（deepseek）」而不是统一的「API 工具调用」
        description=f"{SEARCH_CONSUME_DESCRIPTION}（{provider}）",
    )

