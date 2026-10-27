from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from internal.entity.base_entity import SerializableMixin


class ExecutionMode(str, Enum):
    DIRECT_ANSWER = "direct_answer"
    SINGLE_AGENT = "single_agent"
    SINGLE_AGENT_WITH_TOOLS = "single_agent_with_tools"
    MULTI_AGENT = "multi_agent"
    MULTI_AGENT_PARALLEL = "multi_agent_parallel"
    MULTI_AGENT_SEQUENTIAL = "multi_agent_sequential"
    REJECT_OR_CONFIRM = "reject_or_confirm"


REASONING_EFFORTS = ("none", "low", "medium", "high", "max")


def normalize_reasoning_effort(value: Any, default: str = "medium") -> str:
    """把任意输入归一为合法推理强度；空/非法值回退 default。"""
    text = str(value or "").strip().lower()
    return text if text in REASONING_EFFORTS else default


_MULTI_AGENT_MODES = {
    ExecutionMode.MULTI_AGENT.value,
    ExecutionMode.MULTI_AGENT_PARALLEL.value,
    ExecutionMode.MULTI_AGENT_SEQUENTIAL.value,
}


class RoutingRiskLevel(str, Enum):
    SAFE = "safe"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


@dataclass
class RoutingDecision(SerializableMixin):
    intent: str
    complexity: str
    execution_mode: str
    needs_tools: bool = False
    needs_agent: bool = False
    needs_multi_agent: bool = False
    # 推理强度：none | low | medium | high | max（由指挥官按任务决定）
    reasoning_effort: str = "medium"
    recommended_model_tier: str = "1"
    risk_level: str = RoutingRiskLevel.SAFE.value
    reason: str = ""
    agent_subset: dict | None = None
    tool_subset: dict | None = None
    cost_policy: dict | None = None
    billing_events: list[dict] = None
    task_plan_summary: dict | None = None
    synthesis_summary: dict | None = None

    def __post_init__(self):
        if self.billing_events is None:
            self.billing_events = []
        if self.execution_mode in _MULTI_AGENT_MODES:
            self.needs_multi_agent = True
        if self.execution_mode == ExecutionMode.SINGLE_AGENT_WITH_TOOLS.value:
            self.needs_tools = True
            self.needs_agent = True
        self.reasoning_effort = normalize_reasoning_effort(self.reasoning_effort)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RoutingDecision":
        return cls(
            intent=str(data.get("intent") or ""),
            complexity=str(data.get("complexity") or "simple"),
            execution_mode=str(data.get("execution_mode") or ExecutionMode.SINGLE_AGENT.value),
            needs_tools=bool(data.get("needs_tools")),
            needs_agent=bool(data.get("needs_agent")),
            needs_multi_agent=bool(data.get("needs_multi_agent")),
            reasoning_effort=normalize_reasoning_effort(data.get("reasoning_effort")),
            recommended_model_tier=str(data.get("recommended_model_tier") or "1"),
            risk_level=str(data.get("risk_level") or RoutingRiskLevel.SAFE.value),
            reason=str(data.get("reason") or ""),
            agent_subset=data.get("agent_subset"),
            tool_subset=data.get("tool_subset"),
            cost_policy=data.get("cost_policy"),
            billing_events=data.get("billing_events") or [],
            task_plan_summary=data.get("task_plan_summary"),
            synthesis_summary=data.get("synthesis_summary"),
        )


@dataclass
class RequestContext:
    query: str
    account_id: str = ""
    conversation_id: str = ""
    message_id: str = ""
    image_urls: list[str] = field(default_factory=list)
    # 推理强度提示：空表示由指挥官自行决定
    reasoning_effort: str = ""
    budget_level: str = "normal"
    balance_credits: float = 1.0
    budget_allowed: bool = True
    routing_log_id: str | None = None

    def to_safe_dict(self) -> dict:
        return {
            "query": self.query,
            "account_id": self.account_id,
            "conversation_id": self.conversation_id,
            "message_id": self.message_id,
            "image_url_count": len(self.image_urls),
            "reasoning_effort": self.reasoning_effort,
            "budget_level": self.budget_level,
            "balance_credits": self.balance_credits,
            "budget_allowed": self.budget_allowed,
            "routing_log_id": self.routing_log_id,
        }
