from dataclasses import dataclass
from datetime import datetime, UTC, timedelta
from uuid import UUID

from injector import inject
from sqlalchemy import and_, func, cast, Integer, literal_column, case, or_

from internal.entity.routing_observability_entity import DEFAULT_SENSITIVE_FIELDS
from internal.lib.helper import datetime_to_timestamp
from internal.lib.task_query_display import display_task_query
from internal.model import RoutingLog
from internal.service.global_control_config_service import GlobalControlConfigService
from internal.service.routing_log_redaction_service import RoutingLogRedactionService
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService


ROUTING_LOG_SENSITIVE_FIELDS = tuple({*DEFAULT_SENSITIVE_FIELDS, "user_query"})

# 列表分页上限：与全站 `pkg.paginator.PaginatorReq`（1~50）保持一致，避免单页
# 拉取上百条数百 KB 的 routing_decision 造成 MB 级响应。
PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_MAX = 50

# distribution 单维度最多返回的分组数（防止 `intent` 等长尾维度撑大响应）。
DISTRIBUTION_LIMIT_DEFAULT = 20
DISTRIBUTION_LIMIT_MAX = 100

# distribution 支持的维度（未列出的维度一律 400，不再静默回退 account_id）。
SUPPORTED_DIMENSIONS = (
    "status",
    "invoke_from",
    "execution_mode",
    "intent",
    "model_tier",
    "complexity",
    "model",
    "agent_pool",
    "tool_pool",
    "source",
)

# invoke_from 中文语义标签：成本看板 `source`/`channel` 维度与路由日志展示共用
# 本映射（单一权威入口，禁止在别处再写一份）。
INVOKE_FROM_LABELS = {
    "assistant_agent": "助手",
    "web_app": "Web 应用",
    "debugger": "调试",
    "schedule": "定时任务",
    "service_api": "开放 API",
    "sms": "短信",
}

INVOKE_FROM_UNKNOWN_LABEL = "未知"

# 历史写入缺陷把 `InvokeFrom.XXX` 枚举 repr 直接落库（如 web_app_service 传入枚举
# 而非 `.value`）。读取侧统一归一，避免展示/聚合出现 Python repr。
_LEGACY_ENUM_PREFIX = "InvokeFrom."


def normalize_invoke_from(value) -> str:
    """把 invoke_from 归一为规范代码（`InvokeFrom.ASSISTANT_AGENT` → `assistant_agent`）。"""
    text = str(value or "").strip()
    if text.startswith(_LEGACY_ENUM_PREFIX):
        text = text[len(_LEGACY_ENUM_PREFIX):].strip().lower()
    return text


def invoke_from_expr():
    """invoke_from 归一化 SQL 表达式（唯一权威，供过滤器/分布/成本看板复用）。"""
    return literal_column(
        "COALESCE(NULLIF("
        "CASE WHEN routing_log.invoke_from LIKE 'InvokeFrom.%' "
        "THEN lower(substr(routing_log.invoke_from, 12)) "
        "ELSE routing_log.invoke_from END, ''), 'unknown')"
    )


def invoke_from_label(value) -> str:
    """invoke_from → 中文语义标签（已知枚举中文；未登记代码原样返回；空/unknown 兜底「未知」）。"""
    canonical = normalize_invoke_from(value)
    if canonical in ("", "unknown"):
        return INVOKE_FROM_UNKNOWN_LABEL
    return INVOKE_FROM_LABELS.get(canonical, canonical)


@inject
@dataclass
class RoutingLogService(BaseService):
    db: SQLAlchemy

    @staticmethod
    def _policy() -> dict:
        try:
            return GlobalControlConfigService.get_routing_log()
        except Exception:
            return {"retention_days": 30, "redaction_enabled": False}

    @staticmethod
    def _retention_expires_at(days: int) -> datetime:
        return datetime.now(UTC).replace(tzinfo=None) + timedelta(days=max(int(days), 1))

    @staticmethod
    def _redact(value, *, enabled: bool):
        if not enabled or value is None:
            return value
        try:
            return RoutingLogRedactionService().redact(
                value,
                redaction_enabled=True,
                sensitive_fields=list(ROUTING_LOG_SENSITIVE_FIELDS),
            )
        except Exception:
            return value

    def _prepare_payload(self, fields: dict, *, redaction_enabled: bool) -> dict:
        prepared = dict(fields)
        for key, value in list(prepared.items()):
            if key == "user_query":
                prepared[key] = "[REDACTED]" if redaction_enabled and value else value
            elif isinstance(value, (dict, list)):
                prepared[key] = self._redact(value, enabled=redaction_enabled)
        prepared["redaction_enabled"] = redaction_enabled
        return prepared

    def create_pending(
        self,
        *,
        account_id,
        user_query: str | None = None,
        invoke_from: str | None = None,
        message_id=None,
    ):
        """创建 pending 状态的 routing_log 记录，供编排过程中追加事件。

        编排开始时调用，获取 routing_log_id 供 _emit 追加离散事件。
        编排完成后通过 finalize 更新为最终状态。
        """
        # message_id 归一：RequestContextBuilder 会把缺失值转成空串，而 uuid 列不接受 ''
        # （历史缺陷：无 message_id 的决策在 create 时抛 InvalidTextRepresentation，
        # 整条 routing_log 创建失败并打出堆栈 warning，路由日志出现整段空白）
        normalized_message_id = message_id
        if isinstance(normalized_message_id, str):
            normalized_message_id = normalized_message_id.strip() or None
        policy = self._policy()
        redaction_enabled = bool(policy.get("redaction_enabled"))
        payload = self._prepare_payload(
            {
                "routing_decision": {"status": "pending"},
                "agent_candidates": [],
                "filtered_out_agents": [],
                "tool_candidates": [],
                "filtered_out_tools": [],
                "knowledge_hits": [],
                "billing_events": [],
                "status": "pending",
                "user_query": user_query,
                "invoke_from": invoke_from,
            },
            redaction_enabled=redaction_enabled,
        )
        return self.create(
            RoutingLog,
            account_id=account_id,
            message_id=normalized_message_id,
            retention_expires_at=self._retention_expires_at(int(policy.get("retention_days") or 30)),
            **payload,
        )

    def finalize(self, routing_log_id, **fields) -> None:
        """更新 routing_log 记录为最终状态（按当前配置执行脱敏）。"""
        policy = self._policy()
        payload = self._prepare_payload(
            fields,
            redaction_enabled=bool(policy.get("redaction_enabled")),
        )
        with self.db.auto_commit():
            log = (
                self.db.session.query(RoutingLog)
                .filter(RoutingLog.id == routing_log_id)
                .first()
            )
            if log is None:
                return
            for key, value in payload.items():
                if hasattr(log, key):
                    setattr(log, key, value)

    def record(
        self,
        *,
        account_id: UUID,
        message_id: UUID | None,
        routing_decision: dict,
        agent_candidates: list[dict],
        filtered_out_agents: list[dict],
        tool_candidates: list[dict],
        filtered_out_tools: list[dict],
        knowledge_hits: list[dict],
        billing_events: list[dict],
        status: str = "success",
        user_query: str | None = None,
        task_classification: dict | None = None,
        model_selection: dict | None = None,
        agent_pool_hits: list[dict] | None = None,
        tool_pool_hits: list[dict] | None = None,
        key_usage: dict | None = None,
        cost_summary: dict | None = None,
        latency_ms: int = 0,
        fallback_reason: str | None = None,
        redaction_enabled: bool = False,
        retention_expires_at: datetime | None = None,
        invoke_from: str | None = None,
    ) -> RoutingLog:
        policy = self._policy()
        effective_redaction = bool(redaction_enabled) or bool(policy.get("redaction_enabled"))
        payload = self._prepare_payload(
            {
                "routing_decision": routing_decision,
                "agent_candidates": agent_candidates,
                "filtered_out_agents": filtered_out_agents,
                "tool_candidates": tool_candidates,
                "filtered_out_tools": filtered_out_tools,
                "knowledge_hits": knowledge_hits,
                "billing_events": billing_events,
                "status": status,
                "user_query": user_query,
                "task_classification": task_classification or {},
                "model_selection": model_selection or {},
                "agent_pool_hits": agent_pool_hits or [],
                "tool_pool_hits": tool_pool_hits or [],
                "key_usage": key_usage or {},
                "cost_summary": cost_summary or {},
                "latency_ms": latency_ms,
                "fallback_reason": fallback_reason,
                "invoke_from": invoke_from or "",
            },
            redaction_enabled=effective_redaction,
        )
        if retention_expires_at is None:
            retention_expires_at = self._retention_expires_at(
                int(policy.get("retention_days") or 30)
            )
        return self.create(
            RoutingLog,
            account_id=account_id,
            message_id=message_id,
            retention_expires_at=retention_expires_at,
            **payload,
        )

    def purge_expired(self, *, now: datetime | None = None) -> dict:
        """删除超过留存期的路由日志（Celery 日任务入口）。

        优先按写入时计算的 retention_expires_at 清理；历史行该列为 NULL 时
        按 created_at 与当前 retention_days 兜底，避免旧数据永久堆积。
        """
        current = now or datetime.now(UTC).replace(tzinfo=None)
        policy = self._policy()
        retention_days = max(int(policy.get("retention_days") or 30), 1)
        created_cutoff = current - timedelta(days=retention_days)
        with self.db.auto_commit():
            deleted = (
                self.db.session.query(RoutingLog)
                .filter(
                    or_(
                        and_(
                            RoutingLog.retention_expires_at.isnot(None),
                            RoutingLog.retention_expires_at < current,
                        ),
                        and_(
                            RoutingLog.retention_expires_at.is_(None),
                            RoutingLog.created_at < created_cutoff,
                        ),
                    )
                )
                .delete(synchronize_session=False)
            )
        return {"deleted": int(deleted or 0), "retention_days": retention_days}

    def page(
        self,
        *,
        page: int = 1,
        page_size: int = PAGE_SIZE_DEFAULT,
        account_id: UUID | None = None,
        status: str | None = None,
        agent_id: str | None = None,
        agent_pool: str | None = None,
        tool_name: str | None = None,
        tool_pool: str | None = None,
        model_id: str | None = None,
        key_id: str | None = None,
        invoke_from: str | None = None,
        start_at: datetime | str | int | None = None,
        end_at: datetime | str | int | None = None,
    ) -> dict:
        """分页查询路由日志（列表视图：大字段裁剪，详情走 `detail()`）。

        分页参数在此收敛：page < 1 归一为 1，page_size 限制在 1~PAGE_SIZE_MAX，
        非法值回落默认值——本接口不因负值/零值/超大值返回 500。
        """
        page = max(self._as_int(page, 1), 1)
        page_size = min(max(self._as_int(page_size, PAGE_SIZE_DEFAULT), 1), PAGE_SIZE_MAX)
        filters = {
            "account_id": account_id,
            "status": status,
            "agent_id": agent_id,
            "agent_pool": agent_pool,
            "tool_name": tool_name,
            "tool_pool": tool_pool,
            "model_id": model_id,
            "key_id": key_id,
            "invoke_from": invoke_from,
            "start_at": start_at,
            "end_at": end_at,
        }
        count_query = self._filtered_query(**filters)
        list_query = self._filtered_query(**filters)
        total_record = count_query.count()
        logs = (
            list_query.order_by(RoutingLog.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        serialized_list = [self._serialize(log) for log in logs]
        return {
            "list": serialized_list,
            "paginator": {
                "current_page": page,
                "page_size": page_size,
                "total_record": total_record,
                "total_page": (total_record + page_size - 1) // page_size,
            },
            "summary": self._build_summary(serialized_list, total_record),
        }

    def detail(self, log_id: UUID) -> dict | None:
        """按 ID 返回单条路由日志全量字段（列表已裁剪，详情抽屉按需拉取）。"""
        log = (
            self.db.session.query(RoutingLog)
            .filter(RoutingLog.id == log_id)
            .first()
        )
        return self._serialize(log, detail=True) if log is not None else None

    # ------------------------------------------------------------------
    # 观测中心聚合接口：stats_overview / trend / distribution
    # 与 page() 的「当前页窗口统计」不同，这里全部基于 SQL 全量聚合，
    # 支持 start_at/end_at（秒级时间戳，naive UTC）时间窗过滤。
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_window_value(value) -> datetime | None:
        """把秒级时间戳/ISO 字符串/datetime 统一成 naive UTC datetime（非法值→None）。"""
        if value is None or value == "" or value == 0:
            return None
        if isinstance(value, datetime):
            dt = value
            return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt
        try:
            return datetime.fromtimestamp(int(value), tz=UTC).replace(tzinfo=None)
        except (TypeError, ValueError, OSError):
            pass
        try:
            dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt

    @staticmethod
    def _normalize_window(start_at, end_at):
        """把秒级时间戳/ISO 字符串/datetime 统一成 naive UTC datetime。"""
        return (
            RoutingLogService._parse_window_value(start_at),
            RoutingLogService._parse_window_value(end_at),
        )

    @staticmethod
    def _as_int(value, default: int) -> int:
        """宽松整型转换：非法值回落默认值（分页/limit 参数容错）。"""
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _credits_sql_expr():
        # cost_summary 实际写入 estimated_credits，老数据兼容 total_credits。
        return literal_column(
            "CAST(COALESCE(NULLIF(cost_summary->>'estimated_credits', ''), "
            "NULLIF(cost_summary->>'total_credits', ''), '0') AS NUMERIC)"
        )

    @staticmethod
    def _windowed(query, start_at, end_at):
        start_at, end_at = RoutingLogService._normalize_window(start_at, end_at)
        if start_at is not None:
            query = query.filter(RoutingLog.created_at >= start_at)
        if end_at is not None:
            query = query.filter(RoutingLog.created_at <= end_at)
        return query

    @staticmethod
    def _normalize_dimension_value(value):
        """把空串/None 统一成 unknown，避免图表出现空维度名。"""
        if value is None or str(value).strip() == "":
            return "unknown"
        return str(value)

    def stats_overview(
        self,
        *,
        start_at=None,
        end_at=None,
        status: str | None = None,
        invoke_from: str | None = None,
    ) -> dict:
        """全量窗口聚合（SQL 级）：成功率/回退率/积分/延迟/命中率。"""
        credits_col = cast(self._credits_sql_expr(), Integer)

        agg = self.db.session.query(
            func.count().label("total_count"),
            func.coalesce(
                func.sum(func.cast(case(
                    (RoutingLog.status == "success", 1),
                    else_=0,
                ), Integer)),
                0,
            ).label("success_count"),
            func.coalesce(
                func.sum(func.cast(case(
                    (RoutingLog.status == "fallback", 1),
                    else_=0,
                ), Integer)),
                0,
            ).label("fallback_count"),
            func.coalesce(func.sum(credits_col), 0).label("total_credits"),
            func.coalesce(func.avg(RoutingLog.latency_ms), 0).label("avg_latency_ms"),
            func.coalesce(func.avg(func.cast(case(
                (func.jsonb_array_length(RoutingLog.agent_pool_hits) > 0, 1),
                else_=0,
            ), Integer)), 0).label("agent_pool_hit_rate"),
            func.coalesce(func.avg(func.cast(case(
                (func.jsonb_array_length(RoutingLog.tool_pool_hits) > 0, 1),
                else_=0,
            ), Integer)), 0).label("tool_pool_hit_rate"),
        )
        agg = self._windowed(agg, start_at, end_at)
        if status:
            agg = agg.filter(RoutingLog.status == status)
        if invoke_from:
            agg = agg.filter(invoke_from_expr() == normalize_invoke_from(invoke_from))
        row = agg.first()

        total_count = int(row.total_count or 0)
        total_credits = int(row.total_credits or 0)
        avg_latency_ms = round(float(row.avg_latency_ms or 0), 2)
        agent_pool_hit_rate = round(float(row.agent_pool_hit_rate or 0), 4)
        tool_pool_hit_rate = round(float(row.tool_pool_hit_rate or 0), 4)
        success_count = int(row.success_count or 0)
        fallback_count = int(row.fallback_count or 0)

        status_rows = self.db.session.query(
            RoutingLog.status,
            func.count().label("count"),
            func.coalesce(func.sum(credits_col), 0).label("credits"),
        ).select_from(RoutingLog)
        status_rows = self._windowed(status_rows, start_at, end_at)
        if status:
            status_rows = status_rows.filter(RoutingLog.status == status)
        if invoke_from:
            status_rows = status_rows.filter(invoke_from_expr() == normalize_invoke_from(invoke_from))
        status_rows = status_rows.group_by(RoutingLog.status).all()

        by_status = {}
        for s in status_rows:
            key = self._normalize_dimension_value(s.status)
            by_status[key] = {
                "count": int(s.count or 0),
                "credits": int(s.credits or 0),
            }

        return {
            "total_count": total_count,
            "success_count": success_count,
            "fallback_count": fallback_count,
            "success_rate": round(success_count / total_count, 4) if total_count else 0.0,
            "fallback_rate": round(fallback_count / total_count, 4) if total_count else 0.0,
            "total_credits": total_credits,
            "avg_latency_ms": avg_latency_ms,
            "agent_pool_hit_rate": agent_pool_hit_rate,
            "tool_pool_hit_rate": tool_pool_hit_rate,
            "by_status": by_status,
        }

    def trend(
        self,
        *,
        start_at=None,
        end_at=None,
        granularity: str = "day",
        status: str | None = None,
        invoke_from: str | None = None,
    ) -> dict:
        """按 day/hour 聚合时间序列：请求量 / success / fallback / credits / avg_latency。"""
        trunc = "day" if granularity != "hour" else "hour"
        credits_col = cast(self._credits_sql_expr(), Integer)
        ts_col = func.date_trunc(trunc, RoutingLog.created_at).label("ts")

        query = self.db.session.query(
            ts_col,
            func.count().label("request_count"),
            func.coalesce(
                func.sum(func.cast(case(
                    (RoutingLog.status == "success", 1),
                    else_=0,
                ), Integer)),
                0,
            ).label("success_count"),
            func.coalesce(
                func.sum(func.cast(case(
                    (RoutingLog.status == "fallback", 1),
                    else_=0,
                ), Integer)),
                0,
            ).label("fallback_count"),
            func.coalesce(func.sum(credits_col), 0).label("total_credits"),
            func.coalesce(func.avg(RoutingLog.latency_ms), 0).label("avg_latency_ms"),
        ).select_from(RoutingLog)
        query = self._windowed(query, start_at, end_at)
        if status:
            query = query.filter(RoutingLog.status == status)
        if invoke_from:
            query = query.filter(invoke_from_expr() == normalize_invoke_from(invoke_from))
        query = query.group_by(ts_col).order_by(ts_col)

        rows = query.all()
        points = []
        for r in rows:
            ts_val = r.ts
            if ts_val and ts_val.tzinfo is None:
                ts_val = ts_val.replace(tzinfo=UTC)
            points.append({
                "timestamp": int(ts_val.timestamp()) if ts_val else 0,
                "request_count": int(r.request_count or 0),
                "success_count": int(r.success_count or 0),
                "fallback_count": int(r.fallback_count or 0),
                "total_credits": int(r.total_credits or 0),
                "avg_latency_ms": round(float(r.avg_latency_ms or 0), 2),
            })

        return {"granularity": trunc, "points": points}

    def distribution(
        self,
        *,
        start_at=None,
        end_at=None,
        dimension: str = "execution_mode",
        limit: int = DISTRIBUTION_LIMIT_DEFAULT,
    ) -> dict:
        """按维度做分布聚合（SQL 级，JSONB 取值，空值归 unknown）。

        维度必须在 `SUPPORTED_DIMENSIONS` 内，否则抛 ValueError（路由层转 400）——
        历史上未实现的维度会静默回退 account_id，导致图表出现 UUID 假分布。
        """
        normalized_dimension = str(dimension or "").strip().lower() or "execution_mode"
        dimension_expr = self._dimension_expression(normalized_dimension)
        limit = min(
            max(self._as_int(limit, DISTRIBUTION_LIMIT_DEFAULT), 1),
            DISTRIBUTION_LIMIT_MAX,
        )
        credits_col = cast(self._credits_sql_expr(), Integer)

        query = self.db.session.query(
            dimension_expr.label("name"),
            func.count().label("count"),
            func.coalesce(func.sum(credits_col), 0).label("credits"),
            func.coalesce(func.avg(RoutingLog.latency_ms), 0).label("avg_latency_ms"),
        ).select_from(RoutingLog)
        query = self._windowed(query, start_at, end_at)
        query = query.group_by(dimension_expr).order_by(func.count().desc())
        rows = query.limit(limit).all()

        total_rows = self.db.session.query(func.count().label("total")).select_from(RoutingLog)
        total_rows = self._windowed(total_rows, start_at, end_at)
        grand_total = int(total_rows.first().total or 0)

        items = []
        for r in rows:
            count = int(r.count or 0)
            credits = int(r.credits or 0)
            name = self._normalize_dimension_value(r.name)
            if normalized_dimension == "invoke_from":
                # 枚举 repr 历史脏值归一到规范代码（与过滤器/成本看板同源）
                name = normalize_invoke_from(name) or "unknown"
            items.append({
                "name": name,
                "count": count,
                "credits": credits,
                "avg_latency_ms": round(float(r.avg_latency_ms or 0), 2),
                "percentage": round(count / grand_total * 100, 2) if grand_total else 0.0,
            })

        return {
            "dimension": normalized_dimension,
            "items": items,
            "total_count": grand_total,
        }

    def _dimension_expression(self, dimension: str):
        """构造维度聚合表达式；未声明的维度显式抛 ValueError（不静默换维度）。"""
        if dimension == "status":
            return func.coalesce(func.nullif(RoutingLog.status, ""), "unknown").label("name")
        if dimension == "invoke_from":
            return invoke_from_expr().label("name")
        if dimension == "execution_mode":
            return self._dimension_value_expr(
                "COALESCE(NULLIF(routing_decision->>'execution_mode', ''), "
                "NULLIF(task_classification->>'execution_mode', ''))"
            ).label("name")
        if dimension == "intent":
            return self._dimension_value_expr(
                "COALESCE(NULLIF(routing_decision->>'intent', ''), "
                "NULLIF(task_classification->>'intent', ''))"
            ).label("name")
        if dimension == "model_tier":
            return self._dimension_value_expr(
                "COALESCE(NULLIF(routing_decision->>'recommended_model_tier', ''), "
                "NULLIF(model_selection->>'model_tier', ''))"
            ).label("name")
        if dimension == "complexity":
            return self._dimension_value_expr(
                "COALESCE(task_classification->>'complexity', "
                "routing_decision->>'complexity')"
            ).label("name")
        if dimension == "model":
            return self._dimension_value_expr(
                "COALESCE(NULLIF(model_selection->>'model_display_name', ''), "
                "NULLIF(model_selection->>'execution_model', ''), "
                "NULLIF(model_selection->>'model_id', ''), "
                "NULLIF(model_selection->>'model_tier', ''))"
            ).label("name")
        if dimension == "agent_pool":
            # 真实池名写在 agent_pool_hits[*].agent_pool（部分来源是 metadata.primary_pool）
            return self._dimension_value_expr(
                "COALESCE(agent_pool_hits->0->>'agent_pool', "
                "agent_pool_hits->0->'metadata'->>'primary_pool')"
            ).label("name")
        if dimension == "tool_pool":
            # 工具子池：metadata.tool_pool → source_type → pool
            return self._dimension_value_expr(
                "COALESCE(tool_pool_hits->0->'metadata'->>'tool_pool', "
                "tool_pool_hits->0->>'source_type', tool_pool_hits->0->>'pool')"
            ).label("name")
        if dimension == "source":
            # 路由来源（agent_subset.source，如 conductor），非 invoke_from
            return self._dimension_value_expr(
                "routing_decision->'agent_subset'->>'source'"
            ).label("name")
        raise ValueError(
            f"不支持的维度: {dimension}，可选值: {', '.join(SUPPORTED_DIMENSIONS)}"
        )

    @staticmethod
    def _dimension_value_expr(expr: str):
        return literal_column(f"COALESCE(NULLIF(({expr})::text, ''), 'unknown')")

    def _filtered_query(
        self,
        *,
        account_id: UUID | None,
        status: str | None,
        agent_id: str | None,
        agent_pool: str | None,
        tool_name: str | None,
        tool_pool: str | None,
        model_id: str | None,
        key_id: str | None,
        start_at: datetime | str | int | None = None,
        end_at: datetime | str | int | None = None,
        invoke_from: str | None = None,
    ):
        query = self.db.session.query(RoutingLog)
        if account_id is not None:
            query = query.filter(RoutingLog.account_id == account_id)
        if status:
            query = query.filter(RoutingLog.status == status)
        if agent_id:
            query = query.filter(
                RoutingLog.agent_candidates.contains([{"agent_id": agent_id}])
            )
        if agent_pool:
            # 真实池名在 agent_pool_hits[*].agent_pool；少量历史行写在 pool/metadata。
            # 过滤按「任一命中项匹配」计数，分布维度取首个命中项，两者口径不同属预期。
            query = query.filter(
                or_(
                    RoutingLog.agent_pool_hits.contains([{"agent_pool": agent_pool}]),
                    RoutingLog.agent_pool_hits.contains([{"pool": agent_pool}]),
                    RoutingLog.agent_pool_hits.contains(
                        [{"metadata": {"primary_pool": agent_pool}}]
                    ),
                )
            )
        if tool_name:
            query = query.filter(
                RoutingLog.tool_candidates.contains([{"name": tool_name}])
            )
        if tool_pool:
            # 工具子池：metadata.tool_pool → source_type → pool，跨三种历史键匹配
            # （分布维度按该优先级取首个值，因此 `knowledge` 在分布里可能显示为
            #  user_content_retriever，属同一批数据的两种视角）。
            query = query.filter(
                or_(
                    RoutingLog.tool_pool_hits.contains(
                        [{"metadata": {"tool_pool": tool_pool}}]
                    ),
                    RoutingLog.tool_pool_hits.contains([{"source_type": tool_pool}]),
                    RoutingLog.tool_pool_hits.contains([{"pool": tool_pool}]),
                )
            )
        if model_id:
            query = query.filter(
                RoutingLog.model_selection.contains({"model_id": model_id})
            )
        if key_id:
            query = query.filter(RoutingLog.key_usage.contains({"key_id": key_id}))
        if invoke_from:
            canonical = normalize_invoke_from(invoke_from)
            if canonical:
                # 归一表达式会把历史 `InvokeFrom.XXX` 脏值折回规范代码
                query = query.filter(invoke_from_expr() == canonical)
        start_at, end_at = self._normalize_window(start_at, end_at)
        if start_at:
            query = query.filter(RoutingLog.created_at >= start_at)
        if end_at:
            query = query.filter(RoutingLog.created_at <= end_at)
        return query

    # 列表视图裁剪：单条 routing_decision 可达 100KB（tool_subset.backup_tools /
    # tool_catalog 占绝大部分），列表只需决策摘要。全量走 `detail()`。
    _DECISION_SUMMARY_KEYS = (
        "execution_mode",
        "intent",
        "complexity",
        "risk_level",
        "recommended_model_tier",
        "needs_tools",
        "needs_agent",
        "needs_multi_agent",
        "reasoning_effort",
        "reason",
        "status",
        "execution_status",
        "agent_executed",
        "tool_calls",
        "answer_length",
        "model_failover",
        "synthesis_summary",
        "routing_log_id",
        "cost_policy",
        "billing_events",
        "routing_events",
    )
    _LIST_ITEM_LIMIT = 5
    _LIST_TOOL_NAME_LIMIT = 10

    @classmethod
    def _compact_decision(cls, decision) -> dict:
        """把 routing_decision 压成列表摘要：保留决策字段 + 子集计数/前 N 名称。"""
        if not isinstance(decision, dict):
            return {}
        summary = {key: decision[key] for key in cls._DECISION_SUMMARY_KEYS if key in decision}

        tool_subset = decision.get("tool_subset")
        if isinstance(tool_subset, dict):
            selected = tool_subset.get("selected_tools") or []
            names = [
                str(item.get("name"))
                for item in selected[: cls._LIST_TOOL_NAME_LIMIT]
                if isinstance(item, dict) and item.get("name")
            ]
            summary["tool_subset"] = {
                "selection_reason": tool_subset.get("selection_reason", ""),
                "matched_count": tool_subset.get("matched_count"),
                "selected_tool_count": len(selected) if isinstance(selected, list) else 0,
                "selected_tool_names": names,
                "backup_tool_count": len(tool_subset.get("backup_tools") or []),
                "tool_catalog_count": len(tool_subset.get("tool_catalog") or []),
                "capability_index_count": len(tool_subset.get("capability_index") or []),
                "near_miss_tool_count": len(tool_subset.get("near_miss_tools") or []),
            }

        agent_subset = decision.get("agent_subset")
        if isinstance(agent_subset, dict):
            selected_agents = agent_subset.get("selected_agents") or agent_subset.get("selected") or []
            summary["agent_subset"] = {
                "source": agent_subset.get("source", ""),
                "aggregation_strategy": agent_subset.get("aggregation_strategy", ""),
                "agent_count": len(selected_agents) if isinstance(selected_agents, list) else 0,
                "agents": [
                    {
                        "task_id": item.get("task_id"),
                        "agent_pool": item.get("agent_pool"),
                        "model_tier": item.get("model_tier"),
                    }
                    for item in (selected_agents or [])[: cls._LIST_ITEM_LIMIT]
                    if isinstance(item, dict)
                ],
            }
        return summary

    @classmethod
    def _compact_items(cls, items, *, keep_keys: tuple[str, ...]) -> list[dict]:
        """裁剪候选列表：只保留白名单字段与前 N 条，避免整段描述撑大响应。"""
        if not isinstance(items, list):
            return []
        return [
            {key: item[key] for key in keep_keys if key in item}
            for item in items[: cls._LIST_ITEM_LIMIT]
            if isinstance(item, dict)
        ]

    @classmethod
    def _serialize(cls, log: RoutingLog, *, detail: bool = False) -> dict:
        """序列化路由日志；`detail=False`（列表）裁剪大字段，`detail=True` 返回全量。"""
        if detail:
            routing_decision = log.routing_decision
            agent_candidates = log.agent_candidates
            tool_candidates = log.tool_candidates
        else:
            routing_decision = cls._compact_decision(log.routing_decision)
            agent_candidates = cls._compact_items(
                log.agent_candidates,
                keep_keys=("task_id", "agent_id", "agent_pool", "model_tier", "risk_level", "title"),
            )
            tool_candidates = cls._compact_items(
                log.tool_candidates,
                keep_keys=("name", "source_type", "score", "provider_name", "category"),
            )
        return {
            "id": str(log.id),
            "account_id": str(log.account_id),
            "message_id": str(log.message_id) if log.message_id else "",
            "routing_decision": routing_decision,
            "agent_candidates": agent_candidates,
            "filtered_out_agents": log.filtered_out_agents,
            "tool_candidates": tool_candidates,
            "filtered_out_tools": log.filtered_out_tools,
            "knowledge_hits": log.knowledge_hits,
            "billing_events": log.billing_events,
            "invoke_from": normalize_invoke_from(log.invoke_from),
            # 展示层还原用户原话：去掉定时任务执行前缀与注入的记忆/时间上下文，
            # 原始 prompt 仍完整保留在会话消息里，排查时可回看。
            "user_query": display_task_query(log.user_query),
            "task_classification": log.task_classification,
            "model_selection": log.model_selection,
            "agent_pool_hits": log.agent_pool_hits,
            "tool_pool_hits": log.tool_pool_hits,
            "key_usage": log.key_usage,
            "cost_summary": log.cost_summary,
            "latency_ms": log.latency_ms,
            "fallback_reason": log.fallback_reason or "",
            "redaction_enabled": log.redaction_enabled,
            "retention_expires_at": datetime_to_timestamp(log.retention_expires_at),
            "status": log.status,
            "created_at": datetime_to_timestamp(log.created_at),
        }

    @staticmethod
    def _build_summary(items: list[dict], total_record: int) -> dict:
        success_count = 0
        fallback_count = 0
        total_credits = 0.0
        latency_sum = 0.0
        latency_n = 0
        agent_pool_hit = 0
        tool_pool_hit = 0
        item_count = len(items)
        for item in items:
            try:
                if item.get("status") == "success":
                    success_count += 1
            except Exception:
                pass
            try:
                if item.get("status") == "fallback":
                    fallback_count += 1
            except Exception:
                pass
            try:
                cost_summary = item.get("cost_summary") or {}
                # 真实写入键为 estimated_credits / actual_credits，
                # 老数据可能只有 total_credits / credits。
                credits = None
                for key in ("estimated_credits", "actual_credits", "total_credits", "credits"):
                    if cost_summary.get(key) is not None:
                        credits = cost_summary[key]
                        break
                if credits is not None:
                    total_credits += float(credits)
            except Exception:
                pass
            try:
                latency_ms = item.get("latency_ms")
                if latency_ms is not None:
                    latency_sum += float(latency_ms)
                    latency_n += 1
            except Exception:
                pass
            try:
                if item.get("agent_pool_hits"):
                    agent_pool_hit += 1
            except Exception:
                pass
            try:
                if item.get("tool_pool_hits"):
                    tool_pool_hit += 1
            except Exception:
                pass
        try:
            avg_latency_ms = latency_sum / latency_n if latency_n else 0.0
        except Exception:
            avg_latency_ms = 0.0
        try:
            agent_pool_hit_rate = (
                agent_pool_hit / item_count if item_count else 0.0
            )
        except Exception:
            agent_pool_hit_rate = 0.0
        try:
            tool_pool_hit_rate = (
                tool_pool_hit / item_count if item_count else 0.0
            )
        except Exception:
            tool_pool_hit_rate = 0.0
        return {
            "total_count": total_record,
            "success_count": success_count,
            "fallback_count": fallback_count,
            "total_credits": total_credits,
            "avg_latency_ms": avg_latency_ms,
            "agent_pool_hit_rate": agent_pool_hit_rate,
            "tool_pool_hit_rate": tool_pool_hit_rate,
        }
