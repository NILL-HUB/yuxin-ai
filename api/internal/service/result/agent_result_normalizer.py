from internal.entity.execution_orchestration_entity import OrchestratedAgentResult


class AgentResultNormalizer:
    def normalize(self, result) -> OrchestratedAgentResult:
        try:
            if isinstance(result, OrchestratedAgentResult):
                return self._normalize_from_entity(result)
            if isinstance(result, dict):
                return self._normalize_from_dict(result)
            return self._default()
        except Exception:
            return self._default()

    @staticmethod
    def _normalize_from_entity(result: OrchestratedAgentResult) -> OrchestratedAgentResult:
        confidence = result.confidence
        if not isinstance(confidence, (int, float)):
            confidence = 0.0
        return OrchestratedAgentResult(
            agent_id=result.agent_id or "",
            task_id=result.task_id or "",
            answer=result.answer or "",
            confidence=confidence,
            sources=list(result.sources or []),
            tool_calls=list(result.tool_calls or []),
            warnings=list(result.warnings or []),
            errors=list(result.errors or []),
            cost=dict(result.cost or {}),
            metadata=dict(result.metadata or {}),
            # blocked/blocking_reason 必须一起搬：子 Agent 如实上报「做不了」时，
            # 归一化丢掉这两个字段会让合成层把它当成功结果（answer 里那句
            # 「无法完成：…」被当成正常答复写进最终答案）。
            blocked=bool(getattr(result, "blocked", False)),
            blocking_reason=str(getattr(result, "blocking_reason", "") or ""),
            # awaiting_user 同理必须搬：子 Agent 主动澄清时它是「等用户补充」的
            # 终态；归一化丢掉会让合成层认为这个轮次没有产出，最终答案退化成
            # 「当前任务暂时无法完成」，而不是把澄清问题交给用户。
            awaiting_user=bool(getattr(result, "awaiting_user", False)),
        )

    @staticmethod
    def _normalize_from_dict(data: dict) -> OrchestratedAgentResult:
        return OrchestratedAgentResult.from_dict(data)

    @staticmethod
    def _default() -> OrchestratedAgentResult:
        return OrchestratedAgentResult(
            agent_id="",
            task_id="",
            answer="",
            confidence=0.0,
            sources=[],
            tool_calls=[],
            warnings=[],
            errors=[],
            cost={},
            metadata={},
        )
