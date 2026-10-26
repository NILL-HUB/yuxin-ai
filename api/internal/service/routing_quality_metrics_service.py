from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
import re

from injector import inject

from internal.model import RoutingLog, RoutingQualityFeedbackModel
from pkg.sqlalchemy import SQLAlchemy


# 系统生成的规范化标识（snake_case token）。用于判定执行模式等字段是否为
# 机器枚举而非用户原文——不满足即视为不可展示（脱敏兜底）。
_SAFE_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

# 归一化分类的兜底键（与 UI `semantic.*.unknown` 约定一致）
UNKNOWN_GROUP = "unknown"


@lru_cache(maxsize=1)
def _canonical_intents() -> frozenset[str]:
    """既有分类器的合法意图集合（单一权威：TaskClassifierService）。

    延迟导入避免模块级循环依赖；分类器不可用时退化为空集合，
    归一化仍会回落到执行模式（系统枚举），绝不输出用户原文。
    """
    try:
        from .task_classifier_service import TaskClassifierService

        return frozenset(TaskClassifierService._VALID_INTENTS)
    except Exception:
        return frozenset()


@inject
@dataclass
class RoutingQualityMetricsService:
    db: SQLAlchemy | None = None

    def build_metrics(
        self,
        *,
        routing_logs: list | None = None,
        feedback_items: list | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> dict:
        logs = (
            routing_logs
            if routing_logs is not None
            else self._load_routing_logs(start_at, end_at)
        )
        feedback = (
            feedback_items
            if feedback_items is not None
            else self._load_feedback(start_at, end_at)
        )
        feedback_by_log_id = self._feedback_by_log_id(feedback)
        return {
            "total_count": len(logs),
            "feedback_count": len(feedback),
            "avg_rating": self._round_avg([item.rating for item in feedback]),
            "fallback_rate": self._round_ratio(self._fallback_count(logs), len(logs)),
            "avg_latency_ms": self._round_avg([log.latency_ms for log in logs]),
            "avg_cost_credits": self._round_avg([
                self._cost_credits(log) for log in logs
            ]),
            "quality_by_task_type": self._group_quality(
                logs,
                feedback_by_log_id,
                self._task_type,
            ),
            "quality_by_agent_pool": self._group_quality(
                logs,
                feedback_by_log_id,
                self._agent_pools,
            ),
            "quality_by_tool_pool": self._group_quality(
                logs,
                feedback_by_log_id,
                self._tool_pools,
            ),
            "quality_by_model": self._group_quality(
                logs,
                feedback_by_log_id,
                self._model_tier,
            ),
            # 脱敏真实状态：策略开关取自 admin 配置，实际覆盖数取自日志列
            # （历史数据可能在被开启前写入，二者分别给出，避免给出假的安全感）
            "redaction_enabled": self._redaction_policy_enabled(),
            "redacted_log_count": sum(
                1 for log in logs if getattr(log, "redaction_enabled", False)
            ),
        }

    @staticmethod
    def _redaction_policy_enabled() -> bool:
        try:
            from .global_control_config_service import GlobalControlConfigService

            return bool(GlobalControlConfigService.get_routing_log().get("redaction_enabled"))
        except Exception:
            return False

    def _load_routing_logs(self, start_at, end_at) -> list:
        if self.db is None:
            return []
        query = self.db.session.query(RoutingLog)
        if start_at:
            query = query.filter(RoutingLog.created_at >= start_at)
        if end_at:
            query = query.filter(RoutingLog.created_at <= end_at)
        return query.all()

    def _load_feedback(self, start_at, end_at) -> list:
        if self.db is None:
            return []
        query = self.db.session.query(RoutingQualityFeedbackModel)
        if start_at:
            query = query.filter(RoutingQualityFeedbackModel.created_at >= start_at)
        if end_at:
            query = query.filter(RoutingQualityFeedbackModel.created_at <= end_at)
        return query.all()

    @staticmethod
    def _feedback_by_log_id(feedback_items: list) -> dict:
        result = {}
        for item in feedback_items:
            result.setdefault(str(item.routing_log_id), []).append(item.rating)
        return result

    @staticmethod
    def _fallback_count(logs: list) -> int:
        return len([log for log in logs if getattr(log, "fallback_reason", "")])

    @staticmethod
    def _round_avg(values: list) -> float:
        clean_values = [value for value in values if value is not None]
        if not clean_values:
            return 0
        return round(sum(clean_values) / len(clean_values), 2)

    @staticmethod
    def _round_ratio(count: int, total: int) -> float:
        if total == 0:
            return 0
        return round(count / total, 2)

    @staticmethod
    def _cost_credits(log) -> float:
        cost_summary = getattr(log, "cost_summary", None) or {}
        return cost_summary.get("estimated_credits", 0)

    @staticmethod
    def _decision(log) -> dict:
        return getattr(log, "routing_decision", None) or {}

    def _task_type(self, log) -> list[str]:
        """任务类型归一化：既有意图词表 → 执行模式 → unknown。

        历史实现直接使用 `routing_decision.intent`，而该字段经常是**完整用户句子**
        （历史实测 300+ 个 key，绝大多数是原文），既无法聚合也会泄露用户输入。这里只接受
        既有分类器的合法意图；不合法时回落到系统生成的执行模式 token，并用
        snake_case 正则二次兜底，确保任何用户原文都不会被当作分类输出。
        """
        decision = self._decision(log)
        intent = str(decision.get("intent") or "").strip()
        if intent in _canonical_intents():
            return [intent]

        classification = getattr(log, "task_classification", None) or {}
        execution_mode = str(
            decision.get("execution_mode") or classification.get("execution_mode") or ""
        ).strip()
        if _SAFE_TOKEN_RE.match(execution_mode):
            return [execution_mode]
        return [UNKNOWN_GROUP]

    def _agent_pools(self, log) -> list[str]:
        decision = self._decision(log)
        agent_subset = decision.get("agent_subset") or {}
        decision_pools = agent_subset.get("matched_agent_pools") or []
        if decision_pools:
            return decision_pools
        # 指挥官计划里每个子任务都带 agent_pool（真实池名）
        selected_pools = self._selected_agent_pools(agent_subset)
        if selected_pools:
            return selected_pools
        pools = self._pool_names(
            getattr(log, "agent_pool_hits", None) or [],
            metadata_key="primary_pool",
        )
        return pools or [UNKNOWN_GROUP]

    @staticmethod
    def _selected_agent_pools(agent_subset: dict) -> list[str]:
        pools: list[str] = []
        selected = agent_subset.get("selected_agents") or agent_subset.get("selected") or []
        for item in selected:
            if not isinstance(item, dict):
                continue
            pool = item.get("agent_pool")
            if pool and str(pool) not in pools:
                pools.append(str(pool))
        return pools

    def _tool_pools(self, log) -> list[str]:
        decision_pools = self._decision(log).get("tool_subset", {}).get(
            "matched_tool_pools",
            [],
        )
        if decision_pools:
            return decision_pools
        pools = self._pool_names(
            getattr(log, "tool_pool_hits", None) or [],
            metadata_key="tool_pool",
        )
        return pools or [UNKNOWN_GROUP]

    @staticmethod
    def _pool_names(hits: list, *, metadata_key: str) -> list[str]:
        pools: list[str] = []
        for item in hits:
            if not isinstance(item, dict):
                continue
            metadata = item.get("metadata") or {}
            # 真实数据把池名写在 item.agent_pool / item.pool（元数据仅少量历史行）
            pool = (
                item.get("agent_pool")
                or item.get("pool")
                or metadata.get(metadata_key)
                or item.get("source_type")
            )
            if pool and str(pool) not in pools:
                pools.append(str(pool))
        return pools

    def _model_tier(self, log) -> list[str]:
        return [self._decision(log).get("recommended_model_tier") or "unknown"]

    def _group_quality(self, logs: list, feedback_by_log_id: dict, key_fn) -> dict:
        groups = {}
        for log in logs:
            ratings = feedback_by_log_id.get(str(log.id), [])
            for key in key_fn(log):
                group = groups.setdefault(key, {"count": 0, "ratings": []})
                group["count"] += 1
                group["ratings"].extend(ratings)
        return {
            key: {
                "count": value["count"],
                "avg_rating": self._round_avg(value["ratings"]),
            }
            for key, value in groups.items()
        }
