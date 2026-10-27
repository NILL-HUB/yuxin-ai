from internal.entity.orchestrator_entity import ExecutionMode, RoutingRiskLevel


class ExecutionModeSelectorService:
    """执行形态选择：只按风险、多 Agent 与工具需求决定，不承担思考强度决策。

    思考强度由指挥官输出的 reasoning_effort 独立控制（写入 RoutingDecision），
    不再通过 execution_mode 表达。
    """

    def select(
        self,
        *,
        risk_level: str = RoutingRiskLevel.SAFE.value,
        needs_multi_agent: bool = False,
        needs_tools: bool = False,
        needs_agent: bool = False,
        available_pool_count: int = 0,
        image_count: int = 0,
        preliminary_mode: str = ExecutionMode.DIRECT_ANSWER.value,
    ) -> str:
        if risk_level == RoutingRiskLevel.HIGH.value:
            return ExecutionMode.REJECT_OR_CONFIRM.value
        if needs_multi_agent:
            if available_pool_count > 1:
                return ExecutionMode.MULTI_AGENT_PARALLEL.value
            return ExecutionMode.MULTI_AGENT_SEQUENTIAL.value
        if image_count > 0 and needs_agent:
            return ExecutionMode.SINGLE_AGENT_WITH_TOOLS.value
        if needs_tools and needs_agent:
            return ExecutionMode.SINGLE_AGENT_WITH_TOOLS.value
        if needs_agent:
            return ExecutionMode.SINGLE_AGENT.value
        return preliminary_mode
