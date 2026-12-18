"""对账服务：任务结束后把 usage 事件落库、按定价引擎重算实际/成本算力，
求差多退少补，写对账摘要行，按阈值判定告警。"""
import logging
import math
from decimal import Decimal
from typing import Any

from internal.model.billing import BillingReconciliation, BillingUsageEvent
from internal.service.credit_service import CreditService

logger = logging.getLogger(__name__)


class BillingReconciliationService:
    DEFAULT_ALERT_RATIO = 0.30
    DEFAULT_ALERT_MIN_ABS = 10
    DEFAULT_COST_COVER_RATIO = 1.0

    def __init__(self, session=None, pricing_engine=None, credit_service=None,
                 alert_ratio=None, alert_min_abs=None, cost_cover_ratio=None):
        from internal.extension.database_extension import db
        from internal.core.billing.pricing_engine import PricingEngine
        self.session = session or db.session
        self.pricing_engine = pricing_engine or PricingEngine()
        self.credit_service = credit_service or CreditService(session=self.session)
        self.alert_ratio = alert_ratio if alert_ratio is not None else self.DEFAULT_ALERT_RATIO
        self.alert_min_abs = alert_min_abs if alert_min_abs is not None else self.DEFAULT_ALERT_MIN_ABS
        self.cost_cover_ratio = cost_cover_ratio if cost_cover_ratio is not None else self.DEFAULT_COST_COVER_RATIO

    def persist_event(self, *, task_id: str, model_id, source_type: str, input_tokens: int,
                      output_tokens: int, billing_basis: str, estimated_credits: int,
                      actual_credits: int = 0, cost_credits: int = 0, is_estimated: bool = False,
                      cached_input_tokens: int = 0, price_tier: str = "", moment=None,
                      account_id=None, resource_id=None, resource_kind: str = "model",
                      tool_name: str = "", quantity: int = 0, unit: str = "") -> BillingUsageEvent:
        event = BillingUsageEvent(
            task_id=task_id, model_id=model_id or None,
            account_id=self._uuid_or_none(account_id),
            resource_id=str(resource_id or model_id or "") or None,
            resource_kind=str(resource_kind or "")[:32],
            tool_name=str(tool_name or "")[:128],
            source_type=source_type,
            input_tokens=max(int(input_tokens or 0), 0),
            cached_input_tokens=max(int(cached_input_tokens or 0), 0),
            output_tokens=max(int(output_tokens or 0), 0),
            quantity=max(int(quantity or 0), 0),
            unit=str(unit or "")[:32],
            billing_basis=billing_basis or "provider_usage",
            is_estimated=bool(is_estimated),
            estimated_credits=max(int(estimated_credits or 0), 0),
            actual_credits=max(int(actual_credits or 0), 0),
            cost_credits=max(int(cost_credits or 0), 0),
            price_tier=str(price_tier or "")[:16],
            moment=moment,
        )
        self.session.add(event)
        return event

    def _backfill_event_actuals(self, *, task_id: str, group_actual: dict[str, int]) -> None:
        """把每个模型组的实际算力按 token 比例分摊回写该组的事件行。

        分摊而非"整组写第一行"：同一任务内同模型可能有多轮调用，逐行保留各自
        用量占比更利于审计；末行吸收舍入余数，保证组内合计 == 组实际算力。
        """
        from internal.model.billing import BillingUsageEvent

        for model_id, actual in (group_actual or {}).items():
            if actual <= 0:
                continue
            rows = (
                self.session.query(BillingUsageEvent)
                .filter(
                    BillingUsageEvent.task_id == task_id,
                    BillingUsageEvent.model_id == (model_id or None),
                    # 只回填聚合器写入的 entry 级模型事件（resource_kind='model'）；
                    # 同消息下公共 AI 功能事件（resource_kind=feature_key）已由
                    # charge_for_feature 写入真实实扣额，不能被分摊覆盖为 0。
                    BillingUsageEvent.resource_kind == "model",
                )
                .order_by(BillingUsageEvent.created_at.asc())
                .all()
            )
            if not rows:
                continue
            weights = [
                max(int(r.input_tokens or 0) + int(r.output_tokens or 0), 0) for r in rows
            ]
            total_weight = sum(weights)
            allocated = 0
            for index, (row, weight) in enumerate(zip(rows, weights)):
                if index == len(rows) - 1:
                    share = actual - allocated
                elif total_weight > 0:
                    share = int(round(actual * weight / total_weight))
                else:
                    share = actual // len(rows)
                row.actual_credits = max(int(share), 0)
                allocated += row.actual_credits
            logger.debug(
                "billing_events_actual_backfilled task_id=%s model_id=%s rows=%s actual=%s",
                task_id, model_id, len(rows), actual,
            )

    @staticmethod
    def _uuid_or_none(value):
        if not value:
            return None
        from uuid import UUID

        if isinstance(value, UUID):
            return value
        try:
            return UUID(str(value))
        except (ValueError, AttributeError, TypeError):
            return None

    @staticmethod
    def _cache_hit_rate(cached_tokens: int, prompt_tokens: int) -> float:
        if prompt_tokens <= 0:
            return 0.0
        return round(min(max(cached_tokens / prompt_tokens, 0.0), 1.0), 4)

    def margin_summary(self) -> dict:
        """按计费档位聚合 billing_usage_event 毛利概览。

        usage event 的 estimated_credits 承载售价算力（sell_credits，落库时写入），
        汇总时充当「实际算力」口径；''/flat 等档位归入「常规」。

        缓存口径（2026-11-03）：`input_tokens` 落库的是**未命中**部分，
        `cached_input_tokens` 是命中部分，因此
        `prompt_tokens = input_tokens + cached_input_tokens`，
        命中率 = cached / (input + cached)。
        """
        rows = self.session.query(BillingUsageEvent).all() or []
        buckets = {}
        model_buckets = {}
        uncached_total = 0
        cached_total = 0
        for r in rows:
            uncached = max(int(r.input_tokens or 0), 0)
            cached = max(int(r.cached_input_tokens or 0), 0)
            uncached_total += uncached
            cached_total += cached
            tier = "常规" if str(r.price_tier or "") not in ("peak", "valley") else str(r.price_tier)
            bucket = buckets.setdefault(
                tier,
                {
                    "tier": tier,
                    "calls": 0,
                    "actual_credits": 0,
                    "cost_credits": 0,
                    "margin_credits": 0,
                    "uncached_input_tokens": 0,
                    "cached_input_tokens": 0,
                },
            )
            actual = max(int(r.estimated_credits or 0), 0)
            cost = max(int(r.cost_credits or 0), 0)
            bucket["calls"] += 1
            bucket["actual_credits"] += actual
            bucket["cost_credits"] += cost
            bucket["margin_credits"] += actual - cost
            bucket["uncached_input_tokens"] += uncached
            bucket["cached_input_tokens"] += cached

            model_key = str(r.model_id or "").strip() or "unknown"
            model_bucket = model_buckets.setdefault(
                model_key,
                {
                    "model_id": model_key,
                    "calls": 0,
                    "uncached_input_tokens": 0,
                    "cached_input_tokens": 0,
                },
            )
            model_bucket["calls"] += 1
            model_bucket["uncached_input_tokens"] += uncached
            model_bucket["cached_input_tokens"] += cached

        by_tier = [buckets[k] for k in ("peak", "valley", "常规") if k in buckets]
        for bucket in by_tier:
            prompt_tokens = bucket["uncached_input_tokens"] + bucket["cached_input_tokens"]
            bucket["prompt_tokens"] = prompt_tokens
            bucket["cache_hit_rate"] = self._cache_hit_rate(
                bucket["cached_input_tokens"], prompt_tokens
            )

        total_actual = sum(b["actual_credits"] for b in by_tier)
        total_cost = sum(b["cost_credits"] for b in by_tier)

        # 模型名映射：模型池是小表，一次全量读取避免 N+1；失败时只返回 model_id。
        model_labels = {}
        try:
            from internal.model.resource_pool_entity import ResourcePoolConfig

            for model in self.session.query(ResourcePoolConfig).all() or []:
                model_labels[str(model.id)] = {
                    "provider": str(getattr(model, "provider", "") or ""),
                    "model_name": str(getattr(model, "model_name", "") or ""),
                    "display_name": str(getattr(model, "display_name", "") or ""),
                }
        except Exception:
            logger.debug("模型池名称映射加载失败，缓存报表仅返回 model_id", exc_info=True)

        by_model = []
        for item in model_buckets.values():
            prompt_tokens = item["uncached_input_tokens"] + item["cached_input_tokens"]
            label = model_labels.get(item["model_id"], {})
            by_model.append(
                {
                    **item,
                    "provider": label.get("provider", ""),
                    "model_name": label.get("model_name", ""),
                    "display_name": label.get("display_name", ""),
                    "prompt_tokens": prompt_tokens,
                    "cache_hit_rate": self._cache_hit_rate(
                        item["cached_input_tokens"], prompt_tokens
                    ),
                }
            )
        by_model.sort(key=lambda item: (-item["prompt_tokens"], item["model_id"]))

        prompt_total = uncached_total + cached_total
        return {
            "overall": {
                "actual_credits": total_actual,
                "cost_credits": total_cost,
                "margin_credits": total_actual - total_cost,
            },
            "by_tier": by_tier,
            "cached_input_tokens_total": cached_total,
            "uncached_input_tokens_total": uncached_total,
            "prompt_tokens_total": prompt_total,
            "cache_hit_rate": self._cache_hit_rate(cached_total, prompt_total),
            "by_model": by_model,
        }

    def settle(self, *, task_id: str, account_id, events: list[dict]) -> dict:
        """结算一个任务：重算 → 退补 → 写对账行 → 判定告警。重复调用幂等。

        计价口径（2026-09 修复）：同一任务内同一模型的多笔调用先合并
        token 再统一向上取整（一次 ceil），避免每笔独立 ceil 造成
        “单次调用不足 1 算力也收 1、多次调用重复进位”的系统性多收。
        """
        existing = self.session.query(BillingReconciliation).filter(
            BillingReconciliation.task_id == task_id
        ).one_or_none()
        if existing is not None:
            return {"task_id": task_id, "idempotent": True, "status": existing.status,
                    "alert_flags": list(existing.alert_flags or [])}

        if not events:
            return {"task_id": task_id, "skipped": True, "reason": "no_events"}

        total_estimated = 0
        # 先按 model_id 分组合并 token，再对每组一次 plan_usage（一次 ceil）。
        # 同一任务内多次模型调用（agent 多轮/工具循环）若逐笔 ceil，会把不足
        # 1 算力的小调用重复进位，系统性多收；合并后一次 ceil 才是应收口径。
        # 峰谷计价：组内取最晚 moment 透传，同一任务通常落在同一计价时段。
        merged: dict[str, dict] = {}
        for ev in events:
            total_estimated += max(int(ev.get("estimated_credits") or 0), 0)
            model_id = ev.get("model_id") or ""
            moment = ev.get("moment") or None
            group = merged.setdefault(model_id, {
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_input_tokens": 0,
                "moment": None,
                "billing_basis": "",
                "quantity": 0,
                "unit": "",
            })
            group["input_tokens"] += max(int(ev.get("input_tokens") or 0), 0)
            group["output_tokens"] += max(int(ev.get("output_tokens") or 0), 0)
            group["cached_input_tokens"] += max(int(ev.get("cached_input_tokens") or 0), 0)
            group["quantity"] += max(int(ev.get("quantity") or 0), 0)
            if ev.get("billing_basis"):
                group["billing_basis"] = str(ev.get("billing_basis"))
            if ev.get("unit"):
                group["unit"] = str(ev.get("unit"))
            if group["moment"] is None or (moment is not None and moment > group["moment"]):
                group["moment"] = moment

        total_actual = 0
        total_cost = 0
        total_cost_amount = Decimal("0.000000")
        # 各组实际算力（settle 结束后按 token 分摊回写 BillingUsageEvent.actual_credits）
        group_actual: dict[str, int] = {}
        for model_id, group in merged.items():
            input_tokens = group["input_tokens"]
            output_tokens = group["output_tokens"]
            # 按量事件（per_call）不能按 token 重算：必须按计量数量（秒/次/张）重算，
            # 否则成本会被算成 1 次、毛利完全失真。
            if group["billing_basis"] == "per_call":
                plan = self.pricing_engine.plan_usage(
                    model_id,
                    input_tokens=0,
                    output_tokens=0,
                    quantity=max(group["quantity"], 1),
                    unit=group["unit"],
                    moment=group["moment"],
                )
                total_actual += plan.sell_credits
                total_cost += plan.cost_credits
                group_actual[model_id] = plan.sell_credits
                continue
            plan = self.pricing_engine.plan_usage(
                model_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_input_tokens=group["cached_input_tokens"],
                moment=group["moment"],
            )
            total_actual += plan.sell_credits
            total_cost += plan.cost_credits
            group_actual[model_id] = plan.sell_credits
            # 人民币成本 = tokens × 成本单价/1000（BillingPlan 提供 cost_input_per_1k/cost_output_per_1k）
            cost_rmb = (input_tokens * plan.cost_input_per_1k + output_tokens * plan.cost_output_per_1k) / 1000
            total_cost_amount += Decimal(str(round(cost_rmb, 6)))

        diff = total_actual - total_estimated
        # **不再按 diff 调整用户余额**（2026-12-12 修复，历史 bug）：
        #
        # 本方法旧实现在 diff != 0 时调用 `adjust_credits(diff_credits=diff)`
        # 「多退少补」，前提是「estimated 已在任务开始预扣」。但扣费唯一入口是
        # `BillingUsageAggregator.final()` 前半段——它按**实际用量**
        # （`consume_for_feature` 传真实 token）一次扣清，**从未按 estimated 预扣**。
        # 于是每笔任务都额外退还 `estimated - actual`：实测 2026-08-31 上线至
        # 2026-12-12，生产累计 365 笔退款、净白送 1332 算力（8 个账号），
        # 典型表现为「充 20 万算力，发一条消息后余额变成 200002」。
        #
        # 现在 diff 只保留为**对账观测值**（写入 BillingReconciliation.diff_credits
        # 与告警判定），不再影响用户余额。若将来引入真正的预扣，必须在预扣入口
        # 与本处同时落地，禁止单边恢复 adjust。

        alert_flags = []
        if total_estimated > 0:
            ratio = abs(total_actual - total_estimated) / total_estimated
            if ratio > self.alert_ratio and abs(total_actual - total_estimated) > self.alert_min_abs:
                alert_flags.append("ratio_deviation")
        if total_actual > 0 and total_cost > 0 and (total_cost / total_actual) > self.cost_cover_ratio:
            alert_flags.append("negative_margin")
        if alert_flags:
            # 告警此前只落 alert_flags 列、无主动可观测信号，运维需人工进后台才能发现。
            # 这里补一条结构化 WARN 日志，便于日志侧告警接入（按 flag 分流监控）。
            logger.warning(
                "billing_margin_alert task_id=%s account_id=%s flags=%s "
                "estimated_credits=%d actual_credits=%d cost_credits=%d diff_credits=%d",
                task_id,
                account_id,
                ",".join(alert_flags),
                total_estimated,
                total_actual,
                total_cost,
                diff,
            )

        # 回填用量事件的**实际算力**：管理端计费中心/对账按
        # BillingUsageEvent.actual_credits 求和展示，不写则账单恒为 0
        # （2026-11-21 实测：余额真实扣 4，事件行 actual_credits=0）。
        self._backfill_event_actuals(task_id=task_id, group_actual=group_actual)

        row = BillingReconciliation(
            task_id=task_id, account_id=account_id,
            estimated_credits=total_estimated, actual_credits=total_actual,
            diff_credits=diff, cost_credits=total_cost, cost_amount=total_cost_amount,
            status="settled", alert_flags=alert_flags,
        )
        self.session.add(row)
        return {
            "task_id": task_id,
            "estimated_credits": total_estimated,
            "actual_credits": total_actual,
            "cost_credits": total_cost,
            "diff_credits": diff,
            "alert_flags": alert_flags,
            "idempotent": False,
        }