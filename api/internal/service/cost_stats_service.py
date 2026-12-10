from dataclasses import dataclass
from datetime import datetime, UTC

from injector import inject
from sqlalchemy import func, cast, Integer, literal_column, select, text
from sqlalchemy.types import Text

from internal.model import ResourcePoolConfig
from internal.model.routing_log import RoutingLog
from internal.model.account import Account
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .routing_log_service import invoke_from_expr, invoke_from_label


# 维度白名单：未声明的维度直接 400，禁止静默回退 account_id（历史缺陷：
# agent_pool/tool_pool/provider 等未实现维度全部回退成账号 UUID 假分布）。
SUPPORTED_DIMENSIONS = (
    "user",
    "model",
    "model_tier",
    "status",
    "agent_pool",
    "source",
    "channel",  # 与 source 同义（invoke_from），保留两个名字兼容不同调用方
    "provider",
)

SUPPORTED_GRANULARITIES = ("day", "hour")


@inject
@dataclass
class CostStatsService(BaseService):
    db: SQLAlchemy

    @staticmethod
    def _credits_col():
        # routing_log.cost_summary 实际写入的是 estimated_credits，
        # 老数据可能只有 total_credits，统一兼容两种键。
        # 值可能是 "0" / "0.0" 等字符串，先转 NUMERIC 再转 INTEGER，避免 "0.0" 直接 CAST 失败。
        return cast(
            literal_column(
                "CAST(COALESCE(NULLIF(cost_summary->>'estimated_credits', ''), "
                "NULLIF(cost_summary->>'total_credits', ''), '0') AS NUMERIC)"
            ),
            Integer,
        )

    @staticmethod
    def _token_col(key: str):
        """cost_summary 中的 token 计数表达式（非法/缺失值按 0 计，不抛 SQL 错误）。"""
        raw = f"(cost_summary->>'{key}')"
        return cast(
            literal_column(
                f"CASE WHEN {raw} ~ '^[0-9]+(\\.[0-9]+)?$' THEN {raw}::numeric ELSE 0 END"
            ),
            Integer,
        )

    @staticmethod
    def _dimension_value_expr(expr):
        """把空串/缺失值统一归一到 unknown，避免面板出现空白维度名。"""
        return literal_column(f"COALESCE(NULLIF(({expr})::text, ''), 'unknown')")

    @staticmethod
    def _as_int(value, default: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _normalize_tz_offset(minutes) -> int:
        """时区偏移（分钟，UTC 东为正）：夹在真实时区范围（−12h..+14h）。"""
        value = CostStatsService._as_int(minutes, 0)
        return max(-12 * 60, min(14 * 60, value))

    @staticmethod
    def _model_name_expr():
        """日志中记录的模型名（路由写入 model_id/execution_model/model_display_name）。"""
        return literal_column(
            "COALESCE(NULLIF(model_selection->>'model_display_name', ''), "
            "NULLIF(model_selection->>'execution_model', ''), "
            "NULLIF(model_selection->>'model_id', ''))"
        )

    def overview(self, *, start_at: int | None = None, end_at: int | None = None) -> dict:
        credits_col = self._credits_col()
        query = self.db.session.query(
            func.coalesce(func.sum(credits_col), 0).label("total_credits"),
            func.count().label("total_requests"),
            func.coalesce(func.sum(self._token_col("message_token_count")), 0).label(
                "total_input_tokens"
            ),
            func.coalesce(func.sum(self._token_col("answer_token_count")), 0).label(
                "total_output_tokens"
            ),
        ).select_from(RoutingLog)

        query = self._apply_time_filter(query, start_at, end_at)
        row = query.first()

        total_credits = int(row.total_credits or 0)
        total_requests = int(row.total_requests or 0)
        avg_cost = round(total_credits / total_requests, 2) if total_requests > 0 else 0.0

        return {
            "total_credits": total_credits,
            "total_requests": total_requests,
            "avg_cost_per_request": avg_cost,
            "total_input_tokens": int(row.total_input_tokens or 0),
            "total_output_tokens": int(row.total_output_tokens or 0),
        }

    def by_dimension(
        self,
        *,
        dimension: str = "user",
        start_at: int | None = None,
        end_at: int | None = None,
        limit: int = 100,
    ) -> dict:
        normalized_dimension = str(dimension or "").strip().lower() or "user"
        if normalized_dimension not in SUPPORTED_DIMENSIONS:
            raise ValueError(
                f"不支持的维度: {normalized_dimension}，可选值: "
                f"{', '.join(SUPPORTED_DIMENSIONS)}"
            )
        limit = max(min(self._as_int(limit, 100), 200), 1)

        dimension_expr = self._dimension_expression(normalized_dimension)
        credits_col = self._credits_col()

        query = self.db.session.query(
            dimension_expr.label("name"),
            func.coalesce(func.sum(credits_col), 0).label("total_credits"),
            func.count().label("request_count"),
        ).select_from(RoutingLog)

        query = self._apply_time_filter(query, start_at, end_at)
        query = query.group_by(dimension_expr).order_by(
            func.sum(credits_col).desc()
        )

        # 先算全量分组总成本，确保 limit 截断后百分比仍基于完整数据集
        grand_total_query = self.db.session.query(
            func.coalesce(func.sum(credits_col), 0).label("total_credits")
        ).select_from(RoutingLog)
        grand_total_query = self._apply_time_filter(grand_total_query, start_at, end_at)
        grand_total = int(grand_total_query.first().total_credits or 0)

        rows = query.limit(limit).all()

        items = []
        account_ids = []
        for r in rows:
            try:
                account_ids.append(r.name)
            except Exception:
                pass

        account_name_map = {}
        if normalized_dimension == "user" and account_ids:
            account_name_map = self._resolve_account_names(account_ids)

        for r in rows:
            credits = int(r.total_credits or 0)
            count = int(r.request_count or 0)
            avg = round(credits / count, 2) if count > 0 else 0.0
            pct = round(credits / grand_total * 100, 1) if grand_total > 0 else 0.0
            raw_name = str(r.name or "unknown")
            if normalized_dimension == "user":
                name = account_name_map.get(raw_name, raw_name)
            elif normalized_dimension in ("source", "channel"):
                # 渠道枚举按中文语义输出（assistant_agent → 助手），不暴露 Python repr
                name = invoke_from_label(raw_name)
            else:
                name = raw_name
            items.append({
                "name": name,
                "total_credits": credits,
                "request_count": count,
                "avg_credits": avg,
                "percentage": pct,
            })

        return {
            "dimension": normalized_dimension,
            "items": items,
            "total_credits": grand_total,
        }

    def _resolve_account_names(self, account_ids):
        # 只解析 UUID 形态的账号 ID，避免把非 user 维度的原始值误当成账号查询
        uuid_like_ids = []
        try:
            from uuid import UUID
            for value in account_ids:
                try:
                    UUID(str(value))
                    uuid_like_ids.append(value)
                except (ValueError, TypeError):
                    continue
        except Exception:
            return {}

        if not uuid_like_ids:
            return {}

        try:
            accounts = self.db.session.query(Account).filter(
                Account.id.in_(uuid_like_ids)
            ).all()
        except Exception:
            return {}

        name_map = {}
        for account in accounts:
            account_id = str(account.id)
            display_name = (account.name or "").strip() or (account.username or "").strip()
            if not display_name and (account.email or "").strip():
                display_name = account.email.strip()
            name_map[account_id] = display_name or account_id
        return name_map

    def timeseries(
        self,
        *,
        granularity: str = "day",
        start_at: int | None = None,
        end_at: int | None = None,
        tz_offset_minutes: int = 0,
    ) -> dict:
        normalized_granularity = str(granularity or "").strip().lower() or "day"
        if normalized_granularity not in SUPPORTED_GRANULARITIES:
            raise ValueError(
                f"不支持的粒度: {normalized_granularity}，可选值: "
                f"{', '.join(SUPPORTED_GRANULARITIES)}"
            )
        trunc = normalized_granularity
        credits_col = self._credits_col()
        # 分桶按调用方所在时区：routing_log.created_at 是 naive UTC，直接 date_trunc
        # 会把东八区的自然日拆到两个 UTC 日桶（东八区 00:00–08:00 落到前一个 UTC 日）。
        # 先加时区偏移再截断，返回时把桶时间还原成「本地桶起点对应的 UTC epoch」，
        # 前端按本地时区格式化即是用户看到的日期/小时。
        offset_seconds = self._normalize_tz_offset(tz_offset_minutes) * 60
        ts_source = RoutingLog.created_at
        if offset_seconds:
            ts_source = ts_source + text(
                "make_interval(secs => :tz_offset_seconds)"
            ).bindparams(tz_offset_seconds=offset_seconds)
        ts_col = func.date_trunc(trunc, ts_source).label("ts")

        query = self.db.session.query(
            ts_col,
            func.coalesce(func.sum(credits_col), 0).label("total_credits"),
            func.count().label("request_count"),
        ).select_from(RoutingLog)

        query = self._apply_time_filter(query, start_at, end_at)
        query = query.group_by(ts_col).order_by(ts_col)

        rows = query.all()

        points = []
        for r in rows:
            ts_val = r.ts
            if ts_val and ts_val.tzinfo is None:
                ts_val = ts_val.replace(tzinfo=UTC)
            # 桶值是按「本地时区」截断的伪 UTC 时间，减回偏移才是真实 UTC epoch
            ts = int(ts_val.timestamp()) - offset_seconds if ts_val else 0
            points.append({
                "timestamp": ts,
                "total_credits": int(r.total_credits or 0),
                "request_count": int(r.request_count or 0),
            })

        return {
            "granularity": normalized_granularity,
            "points": points,
        }

    def _dimension_expression(self, dimension: str):
        if dimension == "user":
            return RoutingLog.account_id.cast(Text()).label("name")
        if dimension == "model":
            # 实际数据主要写 execution_model / model_display_name，model_id 可能为空。
            # 注意：这里**不能**回退 model_tier——否则「模型」维度会混进 0-5 档位数字，
            # 与「模型档位」维度语义冲突（2026-11-13 实测：成本面板选「模型档位」
            # 返回的是 agent 池名，真实档位维度缺失）。
            return self._dimension_value_expr(
                "COALESCE(NULLIF(model_selection->>'model_display_name', ''), "
                "NULLIF(model_selection->>'model_id', ''), "
                "NULLIF(model_selection->>'execution_model', ''))"
            ).label("name")
        if dimension == "model_tier":
            # 模型档位（0-5）：路由推荐档位优先，其次实际执行档位。
            return self._dimension_value_expr(
                "COALESCE(NULLIF(routing_decision->>'recommended_model_tier', ''), "
                "NULLIF(model_selection->>'model_tier', ''))"
            ).label("name")
        if dimension == "status":
            return func.coalesce(func.nullif(RoutingLog.status, ""), "unknown").label("name")
        if dimension == "agent_pool":
            # 真实池名在 agent_pool_hits[*].agent_pool（部分来源为 metadata.primary_pool）
            return self._dimension_value_expr(
                "COALESCE(agent_pool_hits->0->>'agent_pool', "
                "agent_pool_hits->0->'metadata'->>'primary_pool')"
            ).label("name")
        if dimension in ("source", "channel"):
            return invoke_from_expr().label("name")
        if dimension == "provider":
            # provider 未写入 routing_log，按模型名回查 resource_pool_config（chat 模型名唯一）
            provider_subquery = (
                select(ResourcePoolConfig.provider)
                .where(
                    ResourcePoolConfig.model_name == self._model_name_expr(),
                    ResourcePoolConfig.model_type == "chat",
                )
                .limit(1)
                .scalar_subquery()
            )
            return func.coalesce(func.nullif(provider_subquery, ""), "unknown").label("name")
        raise ValueError(f"不支持的维度: {dimension}")

    def _apply_time_filter(self, query, start_at: int | None, end_at: int | None):
        if start_at:
            query = query.filter(
                RoutingLog.created_at >= datetime.fromtimestamp(start_at, tz=UTC).replace(tzinfo=None)
            )
        if end_at:
            query = query.filter(
                RoutingLog.created_at <= datetime.fromtimestamp(end_at, tz=UTC).replace(tzinfo=None)
            )
        return query
