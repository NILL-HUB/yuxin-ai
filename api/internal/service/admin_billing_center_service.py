"""Admin 计费中心 / 资源定价聚合服务。

两个入口共用一套聚合口径：
- **资源定价**（挂在模型池）：每个资源行的单价、单位、成本 + 区间实际调用/收入/成本/毛利；
- **计费中心**（独立页）：只分「模型计费 / API 计费」两个分区（用户 2026-11-06 决策），
  顶部总账、按资源、按账号、原始流水。

数据源唯一：`billing_usage_event`（工具/媒体按量事件与模型 token 事件同表）。
历史模型事件 `resource_id` 为空，聚合时回退 `model_id`（模型事件的 model_id 即资源行 id）。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func

from internal.service.resource_billing_service import billing_group

logger = logging.getLogger(__name__)

_DATE_FMT = "%Y-%m-%d"

#: 可作为「按次计费」资源行管理的**工具类**类型（非模型）。
#: 与 `tool_billing_wrapper.resolve_tool_resource()` 查询的 kind 一一对应；
#: 缺一类就会出现「工具在用、却永远查不到价格」的静默漏计费（2026-12-03 实测：
#: 这四类在线上库一行都没有，导致所有内置/MCP/CLI/Skill 调用从未扣费）。
TOOL_PRICING_RESOURCE_TYPES = frozenset({"builtin", "mcp", "skill"})


def _session():
    from internal.extension.database_extension import db

    return db.session


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _parse_day(value: str, *, end: bool = False):
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        day = datetime.strptime(raw[:10], _DATE_FMT)
    except ValueError:
        return None
    return day + timedelta(days=1) if end else day


def _resolve_resource_name(
    rid: str, kind: str, names: dict[str, str], *, fallback_id: str = ""
) -> str:
    """资源展示名解析（单一权威，资源列表与流水列表共用）。

    为什么需要单独一层：模型事件的 `model_id` 有两种形态——
    - 资源行 UUID（能查到 `ResourcePoolConfig.display_name`）；
    - 模型名原文（如 `deepseek/deepseek-v4.1-flash`，历史数据与部分走查路径）。
    原实现只在「查不到」时回退 `resource_kind`，导致列表上显示裸类型名 `model`
    （用户反馈「资源和工具列是空的」的根因之一，2026-11-30）。

    回退链：显式名称 → 资源 id 原文（模型名/IP 工具 id）→ 类型中文名。
    **绝不返回裸类型码**（`model` / `api_tool` 这类英文枚举）。
    """
    key = str(rid or "").strip()
    explicit = str(names.get(key) or "").strip()
    if explicit:
        return explicit
    raw_id = str(fallback_id or key).strip()
    # UUID 形态的 id 对用户无意义，不展示
    if raw_id and not _looks_like_uuid(raw_id):
        return raw_id
    return _KIND_LABELS.get(str(kind or "").strip(), "未知资源")


def _looks_like_uuid(value: str) -> bool:
    from uuid import UUID

    try:
        UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


# 类型码 → 中文名（用户可见；禁止把英文枚举直接塞给用户）
_KIND_LABELS = {
    "model": "模型调用",
    "api_tool": "API 工具",
    "web_search": "联网搜索",
    "mcp": "MCP 工具",
    "skill": "技能",
    "digital_human": "数字人",
    "image": "图像生成",
    "video": "视频生成",
    "audio": "音频/语音",
}


def _uuid_strings(values) -> list[str]:
    """只保留合法 UUID 字符串：历史模型事件的 model_id 是模型名（如 deepseek/...），
    直接塞进 UUID 列的 IN 查询会触发 invalid input syntax for type uuid。"""
    from uuid import UUID

    result = []
    for value in values:
        try:
            result.append(str(UUID(str(value))))
        except (ValueError, AttributeError, TypeError):
            continue
    return result


def _decimal_str(value, digits: int = 6) -> str:
    return f"{Decimal(str(value or 0)):.{digits}f}"


class AdminBillingCenterService:
    def __init__(self, session=None):
        self.session = session or _session()

    # ── 公共 ────────────────────────────────────────────────────────────
    def _range(self, start: str = "", end: str = "") -> tuple[datetime, datetime]:
        now = _now()
        start_dt = _parse_day(start) or now.replace(hour=0, minute=0, second=0, microsecond=0)
        end_dt = _parse_day(end, end=True) or now
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(days=1)
        return start_dt, end_dt

    @staticmethod
    def _resource_kinds_for_group(group: str) -> list[str]:
        from internal.service.resource_billing_service import MODEL_RESOURCE_KINDS

        model_kinds = sorted(MODEL_RESOURCE_KINDS)
        if group == "model":
            return model_kinds
        return []  # api 组用 notin_ 表达，避免枚举所有工具类型

    def _event_filter(self, query, start_dt, end_dt, group: str = "", resource_kind: str = ""):
        from internal.model.billing import BillingUsageEvent

        query = query.filter(
            BillingUsageEvent.created_at >= start_dt,
            BillingUsageEvent.created_at < end_dt,
        )
        if resource_kind:
            query = query.filter(BillingUsageEvent.resource_kind == resource_kind)
        if group == "model":
            query = query.filter(
                BillingUsageEvent.resource_kind.in_(self._resource_kinds_for_group("model"))
            )
        elif group == "api":
            query = query.filter(
                BillingUsageEvent.resource_kind.notin_(self._resource_kinds_for_group("model"))
            )
        return query

    # ── 资源定价 ────────────────────────────────────────────────────────
    def pricing_resources(
        self, *, group: str = "", kind: str = "", search: str = "", start: str = "", end: str = ""
    ) -> dict:
        from internal.model.billing import BillingUsageEvent
        from internal.model.resource_pool_entity import ResourcePoolConfig
        from internal.service.resource_billing_service import feature_billable

        start_dt, end_dt = self._range(start, end)
        rid = func.coalesce(BillingUsageEvent.resource_id, BillingUsageEvent.model_id)
        stats_rows = (
            self.session.query(
                rid.label("rid"),
                func.count(BillingUsageEvent.id).label("calls"),
                func.coalesce(func.sum(BillingUsageEvent.quantity), 0).label("quantity"),
                func.coalesce(func.sum(BillingUsageEvent.estimated_credits), 0).label("sell"),
                func.coalesce(func.sum(BillingUsageEvent.actual_credits), 0).label("actual"),
                func.coalesce(func.sum(BillingUsageEvent.cost_credits), 0).label("cost"),
                func.max(BillingUsageEvent.created_at).label("last_called_at"),
            )
            .filter(
                BillingUsageEvent.created_at >= start_dt,
                BillingUsageEvent.created_at < end_dt,
            )
            .group_by(rid)
            .all()
        )
        stats = {str(row.rid): row for row in stats_rows if row.rid}

        query = self.session.query(ResourcePoolConfig)
        if kind:
            query = query.filter(ResourcePoolConfig.model_type == kind)
        term = str(search or "").strip()
        if term:
            like = f"%{term}%"
            query = query.filter(
                (ResourcePoolConfig.model_name.ilike(like))
                | (ResourcePoolConfig.display_name.ilike(like))
                | (ResourcePoolConfig.provider.ilike(like))
            )
        resources = query.order_by(ResourcePoolConfig.model_type.asc(), ResourcePoolConfig.created_at.asc()).all()

        billable_cache: dict[str, bool] = {}
        items = []
        for resource in resources:
            kind = str(resource.model_type or "")
            resource_group = billing_group(kind)
            if group and resource_group != group:
                continue
            feature_key = self._feature_key_for_kind(kind)
            if feature_key not in billable_cache:
                billable_cache[feature_key] = feature_billable(feature_key) if feature_key else True
            stat = stats.get(str(resource.id))
            sell = int(getattr(stat, "sell", 0) or 0)
            cost = int(getattr(stat, "cost", 0) or 0)
            items.append(
                {
                    "id": str(resource.id),
                    "provider": resource.provider,
                    "model_name": resource.model_name,
                    "display_name": resource.display_name or resource.model_name,
                    "model_type": kind,
                    "billing_group": resource_group,
                    "pricing_mode": str(resource.pricing_mode or "token"),
                    "billing_unit": str(getattr(resource, "billing_unit", "") or "call"),
                    "price_per_call": _decimal_str(resource.price_per_call),
                    "cost_per_call": _decimal_str(resource.cost_per_call),
                    "price_per_1k_tokens": _decimal_str(resource.price_per_1k_tokens),
                    "input_price_per_1k_tokens": _decimal_str(resource.input_price_per_1k_tokens),
                    "output_price_per_1k_tokens": _decimal_str(resource.output_price_per_1k_tokens),
                    "status": resource.status,
                    "billable": billable_cache[feature_key],
                    "feature_key": feature_key,
                    "calls": int(getattr(stat, "calls", 0) or 0),
                    "quantity": int(getattr(stat, "quantity", 0) or 0),
                    "sell_credits": sell,
                    "actual_credits": int(getattr(stat, "actual", 0) or 0),
                    "cost_credits": cost,
                    "margin_credits": sell - cost,
                    "last_called_at": getattr(stat, "last_called_at", None),
                }
            )

        return {
            "list": items,
            "summary": self._summarize_items(items),
            "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
        }

    @staticmethod
    def _feature_key_for_kind(kind: str) -> str:
        """资源类型 → billable 开关的 feature_key（工具类读工具计费开关）。"""
        mapping = {
            # 联网搜索已迁入工具域：实际扣费走 charge_api_tool(feature_key='api_tool')，
            # 定价页必须读同一个开关，不能映射到已下线的 web_search 行。
            "web_search": "api_tool",
            "api_tool": "api_tool",
            "digital_human": "digital_human",
            "mcp": "mcp_tool",
            "skill": "skill_run",
            "builtin": "builtin_tool",
        }
        # 模型类资源不按单资源 billable 开关展示（模型扣费由对话/编排特性控制），
        # 返回空串表示「不适用」，前端不会误显示为「系统承担」。
        if billing_group(kind) == "model":
            return ""
        return mapping.get(kind, "")

    @staticmethod
    def _summarize_items(items: list[dict]) -> dict:
        def _sum(key: str, rows: list[dict]) -> int:
            return sum(int(item.get(key) or 0) for item in rows)

        model_items = [i for i in items if i["billing_group"] == "model"]
        api_items = [i for i in items if i["billing_group"] == "api"]

        def _group(rows: list[dict]) -> dict:
            sell = _sum("sell_credits", rows)
            cost = _sum("cost_credits", rows)
            return {
                "resource_count": len(rows),
                "calls": _sum("calls", rows),
                "quantity": _sum("quantity", rows),
                "sell_credits": sell,
                "actual_credits": _sum("actual_credits", rows),
                "cost_credits": cost,
                "margin_credits": sell - cost,
            }

        return {
            "all": _group(items),
            "model": _group(model_items),
            "api": _group(api_items),
        }

    def create_pricing_resource(self, payload: dict) -> dict:
        """admin 为 MCP/CLI/Skill/内置工具等新建计费资源行（价格 0 起步）。

        为什么这些类型不在模型池 `MODEL_TYPES` 白名单里：它们不是模型，而是
        「可计费的工具」，价格口径是「元/次」；但计费内核与用量事件是同一套。
        此前**没有任何入口**能创建 `builtin`/`mcp`/`skill` 行，而
        `tool_billing_wrapper.resolve_tool_resource()` 只按这些类型查行——
        于是所有工具计费一条都没落过账（2026-12-03 全量核查实测）。
        本方法是这些类型的**唯一创建入口**。
        """
        from uuid import uuid4

        from internal.model.resource_pool_entity import ResourcePoolConfig

        provider = str((payload or {}).get("provider") or "").strip()
        model_type = str((payload or {}).get("model_type") or "").strip()
        if not provider or not model_type:
            from internal.exception import ValidateErrorException

            raise ValidateErrorException(
                message="provider 与 model_type 必填",
                data={"provider": "必填", "model_type": "必填"},
            )
        if model_type not in TOOL_PRICING_RESOURCE_TYPES | {"api_tool"}:
            from internal.exception import ValidateErrorException

            raise ValidateErrorException(
                message=(
                    f"不支持的计费资源类型：{model_type}。可用："
                    f"{', '.join(sorted(TOOL_PRICING_RESOURCE_TYPES | {'api_tool'}))}"
                    "（模型类资源请在模型池创建，图片/视频/语音等按用量计价）"
                )
            )
        existing = (
            self.session.query(ResourcePoolConfig)
            .filter(
                ResourcePoolConfig.provider == provider,
                ResourcePoolConfig.model_type == model_type,
            )
            .one_or_none()
        )
        if existing is not None:
            from internal.exception import ConflictException

            raise ConflictException("该类型下已存在同名资源")
        row = ResourcePoolConfig(
            id=uuid4(),
            provider=provider,
            model_name=str((payload or {}).get("model_name") or provider),
            display_name=str((payload or {}).get("display_name") or provider),
            model_type=model_type,
            scope="platform",
            account_id=None,
            pricing_mode="per_call",
            billing_unit=str((payload or {}).get("billing_unit") or "call"),
            price_per_call=Decimal(str((payload or {}).get("price_per_call") or 0)),
            cost_per_call=Decimal(str((payload or {}).get("cost_per_call") or 0)),
            status="active",
            max_input_tokens=0,
            max_output_tokens=0,
            capabilities=[],
        )
        self.session.add(row)
        self.session.commit()
        return {
            "id": str(row.id),
            "provider": row.provider,
            "model_type": row.model_type,
        }

    # ── 计费中心 ────────────────────────────────────────────────────────
    def summary(self, *, start: str = "", end: str = "") -> dict:
        from internal.model.billing import BillingUsageEvent

        start_dt, end_dt = self._range(start, end)
        rows = (
            self.session.query(
                BillingUsageEvent.resource_kind.label("kind"),
                func.count(BillingUsageEvent.id).label("calls"),
                func.coalesce(func.sum(BillingUsageEvent.quantity), 0).label("quantity"),
                func.coalesce(func.sum(BillingUsageEvent.estimated_credits), 0).label("sell"),
                func.coalesce(func.sum(BillingUsageEvent.actual_credits), 0).label("actual"),
                func.coalesce(func.sum(BillingUsageEvent.cost_credits), 0).label("cost"),
            )
            .filter(
                BillingUsageEvent.created_at >= start_dt,
                BillingUsageEvent.created_at < end_dt,
            )
            .group_by(BillingUsageEvent.resource_kind)
            .all()
        )
        buckets = {
            "model": {"resource_kind_count": 0, "calls": 0, "quantity": 0,
                      "sell_credits": 0, "actual_credits": 0, "cost_credits": 0},
            "api": {"resource_kind_count": 0, "calls": 0, "quantity": 0,
                    "sell_credits": 0, "actual_credits": 0, "cost_credits": 0},
        }
        for row in rows:
            bucket = buckets[billing_group(row.kind)]
            bucket["resource_kind_count"] += 1
            bucket["calls"] += int(row.calls or 0)
            bucket["quantity"] += int(row.quantity or 0)
            bucket["sell_credits"] += int(row.sell or 0)
            bucket["actual_credits"] += int(row.actual or 0)
            bucket["cost_credits"] += int(row.cost or 0)
        for bucket in buckets.values():
            bucket["margin_credits"] = bucket["sell_credits"] - bucket["cost_credits"]
        all_bucket = {
            key: buckets["model"][key] + buckets["api"][key]
            for key in buckets["model"]
        }
        return {
            "all": all_bucket,
            "model": buckets["model"],
            "api": buckets["api"],
            "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
        }

    def resource_breakdown(
        self, *, group: str = "", start: str = "", end: str = ""
    ) -> dict:
        from internal.model.billing import BillingUsageEvent
        from internal.model.resource_pool_entity import ResourcePoolConfig
        start_dt, end_dt = self._range(start, end)
        rid = func.coalesce(BillingUsageEvent.resource_id, BillingUsageEvent.model_id)
        query = self.session.query(
            rid.label("rid"),
            BillingUsageEvent.resource_kind.label("kind"),
            func.count(BillingUsageEvent.id).label("calls"),
            func.coalesce(func.sum(BillingUsageEvent.quantity), 0).label("quantity"),
            func.coalesce(func.sum(BillingUsageEvent.estimated_credits), 0).label("sell"),
            func.coalesce(func.sum(BillingUsageEvent.actual_credits), 0).label("actual"),
            func.coalesce(func.sum(BillingUsageEvent.cost_credits), 0).label("cost"),
            func.max(BillingUsageEvent.created_at).label("last_called_at"),
        )
        query = self._event_filter(
            query, start_dt, end_dt, group=group
        ).group_by(rid, BillingUsageEvent.resource_kind)
        rows = query.all()

        names = {}
        ids = _uuid_strings([r.rid for r in rows if r.rid])
        if ids:
            for resource in (
                self.session.query(ResourcePoolConfig)
                .filter(ResourcePoolConfig.id.in_(ids))
                .all()
            ):
                names[str(resource.id)] = resource.display_name or resource.model_name

        items = []
        for row in rows:
            sell = int(row.sell or 0)
            cost = int(row.cost or 0)
            items.append(
                {
                    "resource_id": str(row.rid or ""),
                    "resource_name": _resolve_resource_name(
                        str(row.rid or ""), str(row.kind or ""), names
                    ),
                    "resource_kind": str(row.kind or ""),
                    "billing_group": billing_group(row.kind),
                    "calls": int(row.calls or 0),
                    "quantity": int(row.quantity or 0),
                    "sell_credits": sell,
                    "actual_credits": int(row.actual or 0),
                    "cost_credits": cost,
                    "margin_credits": sell - cost,
                    "last_called_at": row.last_called_at,
                }
            )
        items.sort(key=lambda item: item["sell_credits"], reverse=True)
        return {"list": items, "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()}}

    def usage_events(
        self,
        *,
        group: str = "",
        source_type: str = "",
        account_id: str = "",
        start: str = "",
        end: str = "",
        current_page: int = 1,
        page_size: int = 20,
    ) -> dict:
        from internal.model.account import Account
        from internal.model.billing import BillingUsageEvent
        from internal.model.resource_pool_entity import ResourcePoolConfig
        from pkg.paginator.paginator import clamp_pagination

        current_page, page_size = clamp_pagination(current_page, page_size)
        start_dt, end_dt = self._range(start, end)
        query = self.session.query(BillingUsageEvent)
        query = self._event_filter(query, start_dt, end_dt, group=group)
        if source_type:
            query = query.filter(BillingUsageEvent.source_type == source_type)
        if account_id:
            query = query.filter(BillingUsageEvent.account_id == account_id)
        total = query.count()
        rows = (
            query.order_by(BillingUsageEvent.created_at.desc())
            .offset((current_page - 1) * page_size)
            .limit(page_size)
            .all()
        )

        account_ids = [r.account_id for r in rows if r.account_id]
        accounts = {}
        if account_ids:
            for account in (
                self.session.query(Account).filter(Account.id.in_(account_ids)).all()
            ):
                accounts[account.id] = account
        resource_ids = [str(r.resource_id or r.model_id or "") for r in rows]
        resources = {}
        uuid_resource_ids = _uuid_strings(resource_ids)
        if uuid_resource_ids:
            for resource in (
                self.session.query(ResourcePoolConfig)
                .filter(ResourcePoolConfig.id.in_(uuid_resource_ids))
                .all()
            ):
                resources[str(resource.id)] = resource

        items = []
        for event in rows:
            account = accounts.get(event.account_id)
            resource_id = str(event.resource_id or event.model_id or "")
            resource = resources.get(resource_id)
            items.append(
                {
                    "id": str(event.id),
                    "created_at": event.created_at,
                    "task_id": event.task_id,
                    "account_id": str(event.account_id) if event.account_id else "",
                    "account_name": (
                        (account.name or account.username or account.email)
                        if account is not None
                        else ""
                    ),
                    "resource_id": resource_id,
                    "resource_name": _resolve_resource_name(
                        resource_id,
                        str(event.resource_kind or ""),
                        (
                            {resource_id: resource.display_name or resource.model_name}
                            if resource is not None
                            else {}
                        ),
                        fallback_id=str(event.model_id or ""),
                    ),
                    "resource_kind": str(event.resource_kind or ""),
                    "billing_group": billing_group(event.resource_kind),
                    "tool_name": str(event.tool_name or ""),
                    "source_type": str(event.source_type or ""),
                    "billing_basis": str(event.billing_basis or ""),
                    "quantity": int(event.quantity or 0),
                    "unit": str(event.unit or ""),
                    "estimated_credits": int(event.estimated_credits or 0),
                    "actual_credits": int(event.actual_credits or 0),
                    "cost_credits": int(event.cost_credits or 0),
                }
            )
        return {
            "list": items,
            "paginator": {
                "total_record": total,
                "total_page": (total + page_size - 1) // page_size if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

    def account_breakdown(
        self, *, group: str = "", start: str = "", end: str = ""
    ) -> dict:
        from internal.model.account import Account
        from internal.model.billing import BillingUsageEvent
        start_dt, end_dt = self._range(start, end)
        query = self.session.query(
            BillingUsageEvent.account_id.label("account_id"),
            func.count(BillingUsageEvent.id).label("calls"),
            func.coalesce(func.sum(BillingUsageEvent.estimated_credits), 0).label("sell"),
            func.coalesce(func.sum(BillingUsageEvent.actual_credits), 0).label("actual"),
            func.coalesce(func.sum(BillingUsageEvent.cost_credits), 0).label("cost"),
        )
        query = self._event_filter(query, start_dt, end_dt, group=group).filter(
            BillingUsageEvent.account_id.isnot(None)
        )
        rows = query.group_by(BillingUsageEvent.account_id).all()

        accounts = {}
        ids = [r.account_id for r in rows if r.account_id]
        if ids:
            for account in (
                self.session.query(Account).filter(Account.id.in_(ids)).all()
            ):
                accounts[account.id] = account

        items = []
        for row in rows:
            account = accounts.get(row.account_id)
            sell = int(row.sell or 0)
            cost = int(row.cost or 0)
            items.append(
                {
                    "account_id": str(row.account_id),
                    "account_name": (
                        (account.name or account.username or account.email)
                        if account is not None
                        else ""
                    ),
                    "calls": int(row.calls or 0),
                    "sell_credits": sell,
                    "actual_credits": int(row.actual or 0),
                    "cost_credits": cost,
                    "margin_credits": sell - cost,
                }
            )
        items.sort(key=lambda item: item["actual_credits"], reverse=True)
        return {"list": items, "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()}}
