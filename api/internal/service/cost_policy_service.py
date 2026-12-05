from dataclasses import dataclass

from internal.entity.orchestrator_entity import normalize_reasoning_effort


@dataclass
class CostPolicyService:
    # 最低可用余额（算力值）：<=0 会把「余额为 0」也判定为允许，额度耗尽的账号
    # 仍可继续对话并扣 0（2026-11-14 实测：0 算力账号可无限对话）。
    # 默认 1 = 至少 1 算力才允许发起任务；余额 0 由调用方返回充值提示。
    # 该数字是**唯一权威**：RequestContextBuilder 的余额门槛引用本类，不再维护第二份。
    minimum_balance_credits: float = 1

    def build_policy(
        self,
        *,
        task_complexity: str,
        budget_level: str,
        balance_credits: float,
        reasoning_effort: str = "medium",
    ) -> dict:
        """按复杂度/预算产出成本策略。

        ## 复杂度词表（2026-12-05 修名称不匹配）

        `ConductorPlan.complexity` 的取值域是 **`simple | moderate | complex`**
        （见 `conductor_entity.py` 与 `conductor_service.ConductorPlanModel` 的
        Field 描述），但本方法此前只判断 `"complex"` 与 **`"medium"`**：

        ```python
        if task_complexity == "complex":  ... max_tool_count=10
        if task_complexity == "medium":   ... max_tool_count=6
        return {... max_tool_count=3}     # 所有非上面两个值
        ```

        **`moderate` 落进了兜底分支** → 拿到 `simple` 的 3 个工具名额。
        任何判为 `moderate` 的计划实际都按 `simple` 执行，成本策略形同虚设。

        `"medium"` 作为历史写法保留（`home_service` 等调用方用过），
        两种写法映射到同一档。
        """
        effort = normalize_reasoning_effort(reasoning_effort, default="medium")
        if balance_credits < self.minimum_balance_credits:
            return {
                "allowed": False,
                "model_tier": "1",
                "max_agent_count": 0,
                "max_tool_count": 0,
                "reasoning_effort": "none",
                "reason": "insufficient_balance",
            }
        if budget_level == "low":
            return {
                "allowed": True,
                "model_tier": "1",
                "max_agent_count": 2,
                "max_tool_count": 4,
                "reasoning_effort": "low",
                "reason": "budget_downgraded",
            }
        if task_complexity == "complex":
            return {
                "allowed": True,
                "model_tier": "3",
                "max_agent_count": 5,
                "max_tool_count": 10,
                "reasoning_effort": effort if effort in {"high", "max"} else "high",
                "reason": "complex_task_full_reasoning",
            }
        if task_complexity in {"moderate", "medium"}:
            return {
                "allowed": True,
                "model_tier": "2",
                "max_agent_count": 3,
                "max_tool_count": 6,
                "reasoning_effort": effort if effort in {"medium", "high"} else "medium",
                "reason": "medium_task_standard_cost",
            }
        return {
            "allowed": True,
            "model_tier": "1",
            "max_agent_count": 1,
            "max_tool_count": 3,
            "reasoning_effort": "low",
            "reason": "simple_task_low_cost",
        }


# 档位排序：数字标识越大通常档位越高（1=经济型, 2=标准型, 3=强力型）
_TIER_RANK = {"1": 0, "2": 1, "3": 2}


@dataclass
class EscalationPolicy:
    minimum_balance_credits: float = 0
    token_escalation_threshold: int = 4000
    balance_downgrade_threshold: float = 100.0
    complexity_escalation: dict = None
    budget_downgrade_map: dict = None

    def __post_init__(self):
        if self.complexity_escalation is None:
            self.complexity_escalation = {
                "simple": "1",
                "medium": "2",
                "complex": "3",
            }
        if self.budget_downgrade_map is None:
            self.budget_downgrade_map = {
                "low": "1",
                "medium": "2",
                "high": "3",
            }


class EscalationPolicyService:
    def __init__(self, policy: EscalationPolicy = None):
        self.policy = policy or EscalationPolicy()

    def should_escalate(self, current_tier: str, token_count: int, task_complexity: str) -> bool:
        target_tier = self.policy.complexity_escalation.get(task_complexity, "2")
        if self._tier_rank(target_tier) > self._tier_rank(current_tier):
            return True
        if token_count > self.policy.token_escalation_threshold:
            return True
        return False

    def should_downgrade(
        self, current_tier: str, balance_credits: float, budget_level: str
    ) -> tuple:
        if balance_credits < self.policy.balance_downgrade_threshold:
            return True, "1"
        target_tier = self.policy.budget_downgrade_map.get(budget_level, "2")
        if self._tier_rank(target_tier) < self._tier_rank(current_tier):
            return True, target_tier
        return False, current_tier

    def resolve_tier(
        self,
        current_tier: str,
        token_count: int = 0,
        task_complexity: str = "simple",
        balance_credits: float = float("inf"),
        budget_level: str = "medium",
    ) -> str:
        should_downgrade, downgrade_tier = self.should_downgrade(
            current_tier, balance_credits, budget_level
        )
        if should_downgrade:
            return downgrade_tier
        if self.should_escalate(current_tier, token_count, task_complexity):
            target_tier = self.policy.complexity_escalation.get(task_complexity, "2")
            return target_tier
        return current_tier

    @staticmethod
    def _tier_rank(tier: str) -> int:
        return _TIER_RANK.get(tier, 1)


