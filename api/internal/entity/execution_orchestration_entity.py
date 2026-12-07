from dataclasses import dataclass, field
from typing import Any


RISK_LEVELS = {"safe", "sensitive", "dangerous"}


@dataclass
class TaskPlanItem:
    task_id: str
    title: str
    description: str = ""
    agent_pool: str = "general"
    required_capabilities: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    execution_order: int = 0
    model_tier: str = ""
    model_id_hint: str = ""
    # 模型能力需求（指挥官按「这个子任务需要模型擅长什么」下达；挑不到才用 model_tier）
    required_model_capabilities: list[str] = field(default_factory=list)
    complexity: str = "simple"
    balance_credits: float = 0.0
    risk_level: str = "safe"
    # 子任务推理强度（none/low/medium/high/max；空=继承 TaskPlan 的档位）
    reasoning_effort: str = ""
    agent_id: str = ""
    # 执行侧解析出的 Agent 显示名（用于任务卡；为空时回退 title）
    agent_name: str = ""
    tools: list[str] = field(default_factory=list)
    # 主代理主动派单的子代理（spawn_subagent）：与编排器拆出的子任务区分，
    # 用于事件/计费/取消归属（2026-11-24 子代理掌控）。
    is_subagent: bool = False
    timeout_seconds: float = 0.0
    retry_count: int = 0
    retry_interval: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskPlanItem":
        return cls(
            task_id=_text(data.get("task_id")),
            title=_text(data.get("title")),
            description=_text(data.get("description")),
            agent_pool=_text(data.get("agent_pool")) or "general",
            required_capabilities=_unique_text_list(data.get("required_capabilities")),
            required_model_capabilities=_unique_text_list(data.get("required_model_capabilities")),
            depends_on=_unique_text_list(data.get("depends_on")),
            execution_order=_non_negative_int(data.get("execution_order")),
            model_tier=_text(data.get("model_tier")) or "1",
            model_id_hint=_text(data.get("model_id_hint")),
            complexity=_text(data.get("complexity")) or "simple",
            balance_credits=_non_negative_float(data.get("balance_credits")),
            risk_level=_risk_level(data.get("risk_level")),
            reasoning_effort=_reasoning_effort(data.get("reasoning_effort")),
            agent_id=_text(data.get("agent_id")),
            tools=_unique_text_list(data.get("tools")),
            timeout_seconds=_non_negative_float(data.get("timeout_seconds")),
            retry_count=_non_negative_int(data.get("retry_count")),
            retry_interval=_non_negative_float(data.get("retry_interval")),
        )

    def to_summary(self) -> dict:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "agent_pool": self.agent_pool,
            "execution_order": self.execution_order,
            "risk_level": self.risk_level,
            "reasoning_effort": self.reasoning_effort,
            "timeout_seconds": self.timeout_seconds,
            "retry_count": self.retry_count,
            "retry_interval": self.retry_interval,
        }


@dataclass
class TaskPlan:
    original_query: str
    items: list[TaskPlanItem] = field(default_factory=list)
    execution_mode: str = "direct_answer"
    reason: str = ""
    aggregation_strategy: str = "concat"
    # 计划级推理强度（子任务未指定时继承）
    reasoning_effort: str = "medium"

    def to_summary(self) -> dict:
        return {
            "execution_mode": self.execution_mode,
            "reason": self.reason,
            "reasoning_effort": self.reasoning_effort,
            "task_count": len(self.items),
            "items": [item.to_summary() for item in self.items],
        }


@dataclass
class OrchestratedAgentResult:
    agent_id: str
    task_id: str
    answer: str = ""
    confidence: float = 0
    sources: list[str] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # 子代理主动申明「无法完成」：无硬错误但任务并未达成的信号，
    # 由 AgentTaskExecutor 按约定标记检测写入，用于触发指挥官重规划。
    blocked: bool = False
    blocking_reason: str = ""
    # 子代理已向用户提问、正在等补充信息（主动澄清的终态）。
    # 它**不是失败**：澄清轮次本来就不产出正文；若把「没正文」当失败，协调器会
    # 整轮重跑，而模型第二次往往不再提问、直接编造缺失信息往下做
    # （2026-12-04 实测：请假申请只问到「请几天/什么理由」，重跑后带具体日期
    # 12月7-8日生成了文档，用户从未给出这些信息）。
    awaiting_user: bool = False
    cost: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        """是否视为失败（硬错误 或 主动申明无法完成）；等用户补充不算失败。"""
        if self.awaiting_user:
            return False
        return bool(self.errors) or self.blocked

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OrchestratedAgentResult":
        return cls(
            agent_id=_text(data.get("agent_id")),
            task_id=_text(data.get("task_id")),
            answer=_text(data.get("answer")),
            confidence=_confidence(data.get("confidence")),
            sources=_unique_text_list(data.get("sources")),
            tool_calls=(
                data.get("tool_calls")
                if isinstance(data.get("tool_calls"), list)
                else []
            ),
            warnings=_unique_text_list(data.get("warnings")),
            errors=_unique_text_list(data.get("errors")),
            blocked=bool(data.get("blocked")),
            blocking_reason=_text(data.get("blocking_reason")),
            # awaiting_user 必须一起搬：协调器用 from_dict 重建结果（
            # execution_coordinator_service.py:525），丢了这个字段会让澄清轮次
            # 重新被当成「无有效结果」，合成层退化成「当前任务暂时无法完成」的
            # 泛化文案，而不是把澄清问题交给用户。
            awaiting_user=bool(data.get("awaiting_user")),
            cost=data.get("cost") if isinstance(data.get("cost"), dict) else {},
            metadata=data.get("metadata") if isinstance(data.get("metadata"), dict) else {},
        )

    def to_user_safe_dict(self) -> dict:
        # awaiting_user 必须带上：本方法的两处消费方都在「决定下一步怎么走」——
        # execution_coordinator_service.py:127 用它构造 repair 反馈（缺这个字段，
        # 澄清轮会被当成普通空结果而触发**整轮重跑**，用户一轮内看到两张澄清卡，
        # 2026-12-08 AB 归因）；:349 用它给下游 agent 当前置上下文。
        return {
            "answer": self.answer,
            "confidence": self.confidence,
            "sources": self.sources,
            "tool_calls": [_safe_tool_call(item) for item in self.tool_calls],
            "warnings": self.warnings,
            "errors": self.errors,
            "blocked": self.blocked,
            "blocking_reason": self.blocking_reason,
            "awaiting_user": self.awaiting_user,
            "cost": self.cost,
        }


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _unique_text_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        text = _text(item)
        if text and text not in result:
            result.append(text)
    return result


def _non_negative_int(value: Any) -> int:
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def _non_negative_float(value: Any) -> float:
    try:
        return max(float(value), 0)
    except (TypeError, ValueError):
        return 0.0


REASONING_EFFORTS = ("none", "low", "medium", "high", "max")


def _reasoning_effort(value: Any) -> str:
    """子任务推理强度：非法/缺失一律回退空串（=继承计划级档位）。"""
    text = _text(value).lower()
    return text if text in REASONING_EFFORTS else ""


def _confidence(value: Any) -> float:
    try:
        return min(max(float(value), 0), 1)
    except (TypeError, ValueError):
        return 0


def _risk_level(value: Any) -> str:
    text = _text(value)
    return text if text in RISK_LEVELS else "safe"


def _safe_tool_call(value: dict) -> dict:
    if not isinstance(value, dict):
        return {}
    return {"name": _text(value.get("name"))}
