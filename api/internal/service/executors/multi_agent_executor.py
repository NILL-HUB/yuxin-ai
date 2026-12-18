"""多智能体执行器。

对齐 Hermes 子代理委派：把路由决策中的多个子任务按 ``TaskPlan`` 交给
``ExecutionCoordinatorService`` 执行（parallel / sequential），执行期间通过
``subtask_started`` / ``subtask_running`` / ``subtask_completed`` SSE 事件实时
推送状态，并把状态写入 ``SubtaskRegistryService`` 供 ``GET /subtasks/<request_id>`` 查询。
"""

import json
import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.core.agent.user_progress import (
    ProgressStatus,
    build_agent_progress_thought,
    build_dispatch_progress_thought,
    is_progress_thought,
    is_user_interactive_thought,
    resolve_task_uuid,
    stamp_agent_progress,
)
from internal.entity.execution_orchestration_entity import TaskPlan, TaskPlanItem
from internal.lib.runtime_context import run_in_app_context
from internal.service.agent_task_executor import AgentTaskExecutor
from internal.service.execution_coordinator_service import (
    ExecutionCoordinatorService,
    resolve_escalation_policy_service,
)
from internal.service.executors.single_agent_executor import SingleAgentExecutor

logger = logging.getLogger(__name__)

_RESULT_MARKER = "__multi_agent_result__"
_ERROR_MARKER = "__multi_agent_error__"
_SENTINEL = "__multi_agent_stop__"

_MULTI_AGENT_MODES = {
    "multi_agent",
    "multi_agent_parallel",
    "multi_agent_sequential",
}

# 智能体卡片明细里展示的完成摘要长度上限（避免把整段答案铺进卡片）
_AGENT_PREVIEW_LIMIT = 120


def _agent_card_event_id(message_id: str, task_id: str) -> UUID:
    """某个智能体卡片的稳定事件 id（running 与 success/error 原地更新同一卡片）。"""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"agent-card:{message_id}:{task_id}")


@dataclass
class MultiAgentExecutor:
    """把多子任务计划经 ExecutionCoordinatorService 统一执行并实时推送状态。"""

    agent_class: type
    agent_config: object = None
    tools: list = field(default_factory=list)
    llm: object = None
    history: list = field(default_factory=list)
    query: str = ""
    # 本轮用户图片输入：随每个子任务的 HumanMessage 一起带给模型
    # （图片与文字同为任务输入，子代理同样需要看到）
    image_urls: list = field(default_factory=list)
    # 非图片附件（音频/视频/文档）转成的文字块：与 SingleAgentExecutor 同源，
    # 让「拆成多子任务」时每个子任务都能看到附件内容（否则子代理答不出附件相关问题）。
    attachment_text: str = ""
    long_term_memory: str = ""
    user_memory: str = ""
    # 活跃用户长期目标（TurnContext 独立 section；非用户入口由 TurnContext 策略过滤）
    user_goals: str = ""
    # 本轮扩展动态来源 section（待办/日程/后台任务/主动动态/工作台）
    turn_context_sections: list = field(default_factory=list)
    subtask_registry: object = None
    cancel_token: object = None
    collected_thoughts: list = field(default_factory=list)
    plan_repairer: object = None
    # 子任务工具解析器：callable(item: TaskPlanItem) -> list[BaseTool]。
    # 由上层注入（复用主链路工具选择 + 挂载链路）；为 None 时所有子任务共用 self.tools。
    subtask_tool_resolver: object = None
    # 子代理身份解析器：callable(agent_id: str) -> SubAgentIdentity | None。
    # 有值时按该 Agent 的角色/模型执行子任务；None 或解析失败回退宿主（旧行为）。
    subagent_identity_resolver: object = None
    # 申请追加工具的 provider：(query, reason, current_tools) -> (说明文本, 新工具列表)。
    # 供子代理执行中用 request_more_tools 动态追加工具（与 subtask_tool_resolver 同源）。
    extra_tool_provider: object = None

    def execute(
        self,
        *,
        query,
        conversation,
        message,
        execution_mode,
        routing_decision=None,
    ):
        conversation_id = str(conversation.id)
        message_id = str(message.id)
        routing_decision = routing_decision or {}
        # 协调器线程句柄：异常路径也要能取消/等待它，避免子代理变孤儿。
        thread = None
        try:
            plan = self._build_plan(query, execution_mode, routing_decision)
            # task_session 持久投影（执行态仍以 SubtaskRegistry 为准）。
            try:
                from internal.extension.database_extension import db as _db
                from internal.service.task_session_service import TaskSessionService

                TaskSessionService(db=_db).register_plan(
                    conversation.id, message.id, list(plan.items)
                )
            except Exception:
                logger.debug("task_session 注册失败（不影响执行）", exc_info=True)
            if self.subtask_registry is not None and self.cancel_token is not None:
                try:
                    self.subtask_registry.register_cancel_token(message_id, self.cancel_token)
                except Exception:
                    logger.debug("注册取消令牌失败", exc_info=True)
            # 先下发完整任务规划，前端据此初始化子任务看板
            yield self._subtask_plan_sse(plan, conversation_id, message_id)
            # 用户面进度：派发了哪几个智能体（前端据此初始化智能体卡片列表）。
            # 多智能体路径的「任务拆解」即这份派发清单，故不再单独发 plan 步骤。
            dispatch_thought = build_dispatch_progress_thought(
                task_id=resolve_task_uuid(message_id),
                agents=[
                    {
                        "id": item.task_id,
                        "name": item.title,
                        "order": item.execution_order,
                    }
                    for item in plan.items
                ],
            )
            self.collected_thoughts.append(dispatch_thought)
            yield self._progress_sse(dispatch_thought, conversation_id, message_id)

            sse_queue: "queue.Queue[Any]" = queue.Queue()

            def _run_coordinator() -> None:
                try:
                    task_executor = _SubtaskTaskExecutor(
                        host=self,
                        sse_queue=sse_queue,
                        conversation_id=conversation_id,
                        message_id=message_id,
                    )
                    coordinator = ExecutionCoordinatorService(
                        executor=task_executor,
                        cancel_token=self.cancel_token,
                        subtask_registry=self.subtask_registry,
                        request_id=message_id,
                        plan_repairer=self.plan_repairer,
                        escalation_policy_service=resolve_escalation_policy_service(),
                    )
                    results = coordinator.execute(plan, request_id=message_id)
                    # 没被真正执行过的子任务（依赖失败被跳过、用户取消）不会经过
                    # TaskExecutor，卡片会永远停在「等待中」。收尾时统一补终态，
                    # 保证每张卡都有确定结果。
                    task_executor.finalize_missing_cards(
                        plan.items,
                        results,
                        cancelled=bool(
                            self.cancel_token is not None
                            and self.cancel_token.is_cancelled()
                        ),
                    )
                    sse_queue.put((_RESULT_MARKER, results))
                except Exception as e:  # noqa: BLE001
                    sse_queue.put((_ERROR_MARKER, e))
                finally:
                    sse_queue.put(_SENTINEL)
                    # 后台任务完成回报：父 run 已结束时（异常/超时/提前返回），
                    # 把未通知的子任务结果作为新一轮输入唤醒父会话；父 run 仍
                    # 活跃时不重复注入（由协调器的 results 聚合）。
                    try:
                        from app.http.module import injector
                        from internal.service.background_task_wake_service import (
                            BackgroundTaskWakeService,
                        )

                        injector.get(BackgroundTaskWakeService).maybe_wake(
                            conversation_id=conversation_id,
                            parent_message_id=message_id,
                        )
                    except Exception:
                        logger.debug("后台任务完成唤醒失败（不影响主流程）", exc_info=True)

            # run_in_app_context：进入 app 上下文并在退出时归还 session
            # （自建线程不在 HTTP teardown / Celery after_return 的回收范围内）。
            from internal.service.model_failover_context import propagate_context

            thread = threading.Thread(
                target=propagate_context(run_in_app_context(_run_coordinator)),
                daemon=True,
            )
            thread.start()

            results = None
            cancelled = False
            last_keepalive_at = time.monotonic()
            while True:
                # 用户停止：0.25s 粒度主动检查，不依赖「下一个事件到达」才收口
                if self.cancel_token is not None and self.cancel_token.is_cancelled():
                    cancelled = True
                    logger.info(
                        "multi_agent 已按停止请求结束 SSE: message_id=%s", message_id
                    )
                    break
                try:
                    item = sse_queue.get(timeout=0.25)
                except queue.Empty:
                    now = time.monotonic()
                    if now - last_keepalive_at >= 15:
                        last_keepalive_at = now
                        yield self._keepalive_sse(conversation_id, message_id)
                    continue
                if item is _SENTINEL:
                    break
                if (
                    isinstance(item, tuple)
                    and len(item) == 2
                    and isinstance(item[0], str)
                    and item[0].startswith("__")
                ):
                    marker, payload = item
                    if marker == _RESULT_MARKER:
                        results = payload
                    elif marker == _ERROR_MARKER:
                        raise payload
                    continue
                if isinstance(item, str):
                    yield item

            if results and not cancelled:
                final_answer, synthesis_meta = self._aggregate(
                    results,
                    plan.aggregation_strategy,
                )
                for result in results:
                    yield self._billing_delta_sse(result, conversation_id, message_id)
                yield self._message_sse(
                    final_answer,
                    synthesis_meta,
                    conversation_id,
                    message_id,
                )
            # 生命周期收尾：正常结束也要等协调器线程退出（通常是立即返回），
            # 避免线程里的 mark_* 在 SSE 结束之后才落库、与任务坞轮询赛跑。
            self._shutdown_coordinator_thread(thread, cancel=False)
            yield self._agent_end_sse(conversation_id, message_id)
        except Exception as e:
            logger.warning("MultiAgentExecutor 执行失败: %s", e, exc_info=True)
            # 异常/停止：取消协调器并等待线程收口，绝不让子代理成为无人管理的孤儿。
            self._shutdown_coordinator_thread(thread, cancel=True)
            yield self._fallback_sse(conversation_id, message_id)
            yield self._agent_end_sse(conversation_id, message_id)

    def _shutdown_coordinator_thread(self, thread, *, cancel: bool) -> None:
        """取消并等待协调器线程退出（幂等；失败只记日志）。

        历史缺陷：协调器跑在 daemon 线程里，用户停止/异常/进程退出时主流程直接
        返回，线程被遗弃——子任务状态永远停在 running，任务坞显示几百分钟。
        """
        if cancel:
            try:
                if self.cancel_token is not None:
                    self.cancel_token.cancel()
            except Exception:
                logger.debug("取消协调器令牌失败", exc_info=True)
        if thread is None:
            return
        try:
            thread.join(timeout=5.0)
            if thread.is_alive():
                logger.warning(
                    "协调器线程 5s 内未退出（已放弃等待） message=%s", self.message_id
                )
        except Exception:
            logger.debug("等待协调器线程失败", exc_info=True)

    def _build_plan(self, query, execution_mode, routing_decision: dict) -> TaskPlan:
        mode = execution_mode if execution_mode in _MULTI_AGENT_MODES else "multi_agent_parallel"
        task_plan_summary = routing_decision.get("task_plan_summary") or {}
        agents = task_plan_summary.get("agents") or []
        if not agents:
            agent_subset = routing_decision.get("agent_subset") or {}
            agents = (
                agent_subset.get("selected")
                or agent_subset.get("selected_agents")
                or []
            )

        items: list[TaskPlanItem] = []
        for index, agent in enumerate(agents):
            if not isinstance(agent, dict):
                continue
            task_id = str(agent.get("task_id") or f"task-{index + 1}")
            items.append(
                TaskPlanItem(
                    task_id=task_id,
                    title=str(agent.get("title") or f"子任务 {index + 1}"),
                    description=str(agent.get("description") or query),
                    agent_pool=str(agent.get("agent_pool") or "general"),
                    required_capabilities=list(agent.get("required_capabilities") or []),
                    depends_on=list(agent.get("depends_on") or []),
                    execution_order=int(agent.get("execution_order") or index),
                    model_tier=str(agent.get("model_tier") or ""),
                    model_id_hint=str(agent.get("model_id_hint") or ""),
                    required_model_capabilities=list(agent.get("required_model_capabilities") or []),
                    complexity=str(agent.get("complexity") or "simple"),
                    balance_credits=float(agent.get("balance_credits") or 0),
                    risk_level=str(agent.get("risk_level") or "safe"),
                    reasoning_effort=str(agent.get("reasoning_effort") or ""),
                    agent_id=str(agent.get("agent_id") or task_id),
                    tools=list(agent.get("tools") or []),
                    timeout_seconds=float(agent.get("timeout_seconds") or 0),
                    retry_count=int(agent.get("retry_count") or 0),
                    retry_interval=float(agent.get("retry_interval") or 0),
                )
            )

        if not items:
            items.append(
                TaskPlanItem(
                    task_id="task-1",
                    title="子任务",
                    description=query,
                    agent_pool="general",
                )
            )

        return TaskPlan(
            original_query=query,
            items=items,
            execution_mode=mode,
            reason=str(routing_decision.get("reason") or "multi_agent"),
            aggregation_strategy=self._aggregation_strategy(routing_decision),
            reasoning_effort=str(routing_decision.get("reasoning_effort") or "medium"),
        )

    @staticmethod
    def _aggregation_strategy(routing_decision: dict) -> str:
        task_plan_summary = routing_decision.get("task_plan_summary") or {}
        strategy = str(
            task_plan_summary.get("aggregation_strategy")
            or routing_decision.get("aggregation_strategy")
            or "concat"
        )
        return strategy if strategy in {"concat", "summarize", "best_of"} else "concat"

    def _aggregate(self, results, strategy: str):
        try:
            from internal.service.result_synthesizer_service import ResultSynthesizerService

            synthesis = ResultSynthesizerService().synthesize(
                results,
                original_query=self.query,
                errors=[
                    error
                    for result in results
                    for error in list(getattr(result, "errors", []) or [])
                ],
                cost_summary={},
                aggregation_strategy=strategy,
                llm=self.llm,
            )
        except Exception:
            logger.warning("ResultSynthesizerService 合成失败，回退拼接", exc_info=True)
            return self._concat_fallback(results)
        return synthesis["final_answer"], {
            "summary": synthesis.get("summary", ""),
            "confidence": float(synthesis.get("confidence", 0) or 0),
            "visible_sources": list(synthesis.get("visible_sources", []) or []),
            "user_warnings": list(synthesis.get("user_warnings", []) or []),
        }

    @staticmethod
    def _concat_fallback(results) -> tuple[str, dict]:
        answers = [
            str(result.answer or "").strip()
            for result in results
            if str(result.answer or "").strip()
        ]
        summary = "\n\n".join(answers)
        sources: list[str] = []
        warnings: list[str] = []
        confidence_values: list[float] = []
        for result in results:
            for source in list(getattr(result, "sources", []) or []):
                if source not in sources:
                    sources.append(str(source))
            for warning in list(getattr(result, "warnings", []) or []):
                if warning not in warnings:
                    warnings.append(str(warning))
            try:
                confidence_values.append(float(result.confidence or 0))
            except (TypeError, ValueError):
                confidence_values.append(0.0)
        return summary, {
            "summary": summary,
            "confidence": round(sum(confidence_values) / len(confidence_values), 4)
            if confidence_values
            else 0.0,
            "visible_sources": sources,
            "user_warnings": warnings,
        }

    @staticmethod
    def _progress_sse(
        thought: AgentThought,
        conversation_id: str,
        message_id: str,
    ) -> str:
        """用户面进度事件 → SSE（复用单智能体执行器的统一转换）。"""
        return SingleAgentExecutor._thought_to_realtime_sse(
            thought, conversation_id, message_id
        )

    @staticmethod
    def _subtask_plan_sse(plan: TaskPlan, conversation_id: str, message_id: str) -> str:
        items = [
            {
                "task_id": item.task_id,
                "title": item.title,
                "description": item.description,
                "depends_on": list(item.depends_on),
                "execution_order": item.execution_order,
                "agent_id": item.agent_id,
                "tools": list(item.tools),
                "risk_level": item.risk_level,
                "timeout_seconds": item.timeout_seconds,
                "retry_count": item.retry_count,
                "retry_interval": item.retry_interval,
            }
            for item in plan.items
        ]
        payload = {
            "id": message_id,
            "task_id": message_id,
            "conversation_id": conversation_id,
            "message_id": message_id,
            "execution_mode": plan.execution_mode,
            "aggregation_strategy": plan.aggregation_strategy,
            "reason": plan.reason,
            "task_count": len(plan.items),
            "items": items,
        }
        return f"event: {QueueEvent.SUBTASK_STARTED.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _subtask_running_sse(item: TaskPlanItem, conversation_id: str, message_id: str) -> str:
        payload = {
            "id": message_id,
            "task_id": item.task_id,
            "agent_id": item.agent_id or item.task_id,
            "status": "running",
            # 子任务自检索后的实际工具名列表（执行前解析，故此处已填充）
            "tools": list(item.tools),
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
        return f"event: {QueueEvent.SUBTASK_RUNNING.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _subtask_completed_sse(
        item: TaskPlanItem,
        result: dict,
        conversation_id: str,
        message_id: str,
    ) -> str:
        errors = list(result.get("errors") or [])
        # blocked（子 Agent 如实上报「无法完成」）在卡片上也必须是 failed：
        # 此前只看 errors，导致"做不了"的子任务在时间线上显示为已完成（用户看不出失败）。
        blocked = bool(result.get("blocked"))
        payload = {
            "id": message_id,
            "task_id": item.task_id,
            "agent_id": str(result.get("agent_id") or item.agent_id or item.task_id),
            "status": "failed" if (errors or blocked) else "completed",
            "answer_preview": str(result.get("answer") or "")[:200],
            "confidence": float(result.get("confidence") or 0),
            "errors": errors,
            "blocked": blocked,
            "blocking_reason": str(result.get("blocking_reason") or ""),
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
        return f"event: {QueueEvent.SUBTASK_COMPLETED.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _keepalive_sse(conversation_id: str, message_id: str) -> str:
        payload = {
            "id": message_id,
            "event": QueueEvent.AGENT_THOUGHT.value,
            "thought": "多智能体任务执行中，请稍候，我会持续更新子任务状态。",
            "observation": "",
            "tool": "",
            "tool_input": {},
            "answer": "",
            "conversation_id": conversation_id,
            "message_id": message_id,
            "latency": 0.0,
            "total_token_count": 0,
        }
        return (
            f"event: {QueueEvent.AGENT_THOUGHT.value}\n"
            f"data:{json.dumps(payload, ensure_ascii=False)}\n\n"
        )

    @staticmethod
    def _billing_delta_sse(result, conversation_id: str, message_id: str) -> str:
        token_usage = (result.metadata or {}).get("token_usage") or {}
        if not token_usage:
            return ""
        from internal.entity.billing_metering_entity import (
            BillingEventType,
            BillingUsageDelta,
        )

        input_tokens = int(token_usage.get("prompt_tokens") or 0)
        output_tokens = int(token_usage.get("completion_tokens") or 0)
        cached_input_tokens = int(token_usage.get("cached_input_tokens") or 0)
        total_tokens = max(input_tokens, 0) + max(output_tokens, 0)
        if total_tokens <= 0:
            return ""
        delta_credits = int(total_tokens / 1000)
        billing_delta = BillingUsageDelta(
            event_type=BillingEventType.DELTA.value,
            task_id=message_id,
            source_type="model",
            source_name="multi_agent",
            delta_credits=delta_credits,
            total_credits=delta_credits,
            reason="agent_llm_invoke",
            metadata={
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cached_input_tokens": cached_input_tokens,
                "model_id": token_usage.get("model")
                or (result.metadata or {}).get("model")
                or "",
                "task_id": result.task_id,
            },
        )
        return f"event: {BillingEventType.DELTA.value}\ndata:{json.dumps(billing_delta.to_sse())}\n\n"

    @staticmethod
    def _message_sse(
        final_answer: str,
        synthesis_meta: dict,
        conversation_id: str,
        message_id: str,
    ) -> str:
        payload = {
            "answer": final_answer or "多智能体执行完成，但未获得有效回答。",
            "id": message_id,
            "conversation_id": conversation_id,
            "message_id": message_id,
            "summary": synthesis_meta.get("summary", ""),
            "confidence": synthesis_meta.get("confidence", 0.0),
            "visible_sources": synthesis_meta.get("visible_sources", []),
            "user_warnings": synthesis_meta.get("user_warnings", []),
        }
        return f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _agent_end_sse(conversation_id: str, message_id: str) -> str:
        payload = {
            "id": message_id,
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
        return f"event: {QueueEvent.AGENT_END.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _fallback_sse(conversation_id: str, message_id: str) -> str:
        payload = {
            "answer": "多智能体执行遇到问题，请稍后重试。",
            "id": message_id,
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
        return f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"


class SubtaskCancelledError(Exception):
    """用户取消了单个子代理（只终止该任务，同轮其它子任务继续）。"""


class _SubtaskTaskExecutor:
    """ExecutionCoordinator 的 TaskExecutor 适配：每个子任务包一层实时事件。

    子代理事件分两路处理（用户面/技术面分离）：

    - **技术面**：子代理全部 ``AgentThought`` 原样进 ``host.collected_thoughts``
      落库，供管理端/调试面查看（CoT、工具参数、原始结果都在这里）。
    - **用户面**：只放行 ``agent_progress``，打上智能体归属后转 SSE —— 前端在
      该智能体的卡片里显示实时明细。子代理的 ``agent_message``（正文 chunk）
      **不再进入主流**，避免把子任务草稿混进主答案气泡（主答案只由合成结果产出）。
    """

    def __init__(
        self,
        *,
        host: MultiAgentExecutor,
        sse_queue: "queue.Queue[Any]",
        conversation_id: str,
        message_id: str,
    ):
        self.host = host
        self.sse_queue = sse_queue
        self.conversation_id = conversation_id
        self.message_id = message_id
        # 已收到终态（success/error/cancelled）的子任务；收尾时只补未收到终态的卡片，
        # 避免把已正常结束的卡片覆盖成「已取消」。
        self._terminal_task_ids: set[str] = set()

    def _resolve_subagent_identity(self, item: TaskPlanItem):
        """按 item.agent_id 解析子代理身份；无 id/无效/不可用时返回 None（回退宿主）。

        只有形如 UUID 的 ``agent_id`` 才会走解析——历史数据里 ``agent_id`` 可能是
        任务标识（t1/t2），必须原样回退，避免把任务标识当 App id 查询。
        """
        raw = str(getattr(item, "agent_id", "") or "").strip()
        if not raw or raw == str(getattr(item, "task_id", "") or ""):
            return None
        resolver = getattr(self.host, "subagent_identity_resolver", None)
        if resolver is None:
            return None
        try:
            identity = resolver(raw)
        except Exception:
            logger.warning("子代理身份解析异常，回退宿主 task=%s", item.task_id, exc_info=True)
            return None
        if identity is None:
            return None
        item.agent_name = getattr(identity, "display_name", "") or getattr(item, "title", "")
        logger.info(
            "子任务按 Agent 身份执行 task=%s agent=%s",
            item.task_id,
            item.agent_name,
        )
        return identity

    def _emit_agent_progress(
        self,
        item: TaskPlanItem,
        *,
        status: ProgressStatus,
        text: str = "",
    ) -> None:
        """智能体卡片生命周期进度（running → success/error，同一 event_id 原地更新）。"""
        thought = build_agent_progress_thought(
            task_id=resolve_task_uuid(self.message_id),
            event_id=_agent_card_event_id(self.message_id, item.task_id),
            agent_id=item.task_id,
            agent_name=item.agent_name or item.title,
            status=status,
            text=text,
        )
        sse = MultiAgentExecutor._progress_sse(
            thought, self.conversation_id, self.message_id
        )
        if sse:
            self.sse_queue.put(sse)
        if status in (
            ProgressStatus.SUCCESS,
            ProgressStatus.ERROR,
            ProgressStatus.CANCELLED,
        ):
            self._terminal_task_ids.add(str(item.task_id))

    def finalize_missing_cards(
        self,
        items: list[TaskPlanItem],
        results: list,
        *,
        cancelled: bool = False,
    ) -> None:
        """给未执行过的子任务补终态（依赖失败跳过 / 用户取消）。

        协调器对「依赖失败被跳过」与「取消后未调度」的子任务直接给出结果，不会经过
        ``execute``，因此卡片会永远停在「等待中」（2026-11-02 真实走查缺陷）。
        """
        result_by_id = {str(getattr(result, "task_id", "")): result for result in results}
        for item in items:
            task_id = str(item.task_id)
            if task_id in self._terminal_task_ids:
                continue
            result = result_by_id.get(task_id)
            if result is not None:
                status = (
                    ProgressStatus.ERROR if getattr(result, "failed", False)
                    else ProgressStatus.SUCCESS
                )
                text = self._result_preview({"answer": getattr(result, "answer", "")})
            elif cancelled:
                status = ProgressStatus.CANCELLED
                text = ""
            else:
                # 计划已列出但既无结果也没被调度：不能让用户对着「等待中」猜。
                status = ProgressStatus.ERROR
                text = ""
            self._emit_agent_progress(item, status=status, text=text)

    def _resolve_llm_for_item(self, item: TaskPlanItem, identity=None):
        """子任务独立配模（按「硬约束 → 显式绑定 → 指挥官提示 → 档位」逐级回退）：

        1. `required_model_capabilities`：视觉/长上下文等**硬能力要求**优先，
           不能为了稳定使用不支持该能力的绑定模型；
        2. 子代理身份的 `model_id`：Agent 显式绑定优先于指挥官的模型提示——
           同一 Agent 的子任务稳定走同一模型（缓存友好、成本可预期），
           否则「绑定」形同虚设；
        3. `model_id_hint`：仅在 Agent 没有显式绑定时生效；
        4. `model_tier`：只有预算档位 → 按档位取（失败再用身份档位）；
        5. 都不成立或解析失败 → host.llm（宿主主模型）。

        与旧实现的关键差别：旧顺序是 `hint → capabilities → 绑定 → tier`，
        LLM 的随机输出会覆盖人工绑定，同一 Agent 每次规划可能落到不同模型；
        新顺序把「人工绑定」放在 hint 之前，并让能力约束保持最高优先级。
        """
        from internal.service.language_model_service import LanguageModelService

        caps = list(getattr(item, "required_model_capabilities", None) or [])
        identity_model_id = str(getattr(identity, "model_id", "") or "").strip()

        if caps:
            llm, model, reason = LanguageModelService.get_chat_model_by_capabilities(caps)
            if llm is not None:
                logger.info(
                    "子任务按能力配模 task=%s caps=%s model=%s",
                    item.task_id,
                    caps,
                    getattr(model, "model_name", ""),
                )
                return llm
            logger.info("子任务按能力未选中模型，继续回退 task=%s reason=%s", item.task_id, reason)

        if identity is not None and identity_model_id:
            llm, reason = LanguageModelService.get_chat_model_by_model_id(identity_model_id)
            if llm is not None:
                logger.info(
                    "子任务按 Agent 配置配模 task=%s agent=%s",
                    item.task_id,
                    getattr(identity, "display_name", ""),
                )
                return llm
            logger.info(
                "子任务 Agent 模型不可用，继续回退 task=%s reason=%s", item.task_id, reason
            )

        hint = str(getattr(item, "model_id_hint", "") or "").strip()
        if hint and not identity_model_id:
            llm, reason = LanguageModelService.get_chat_model_by_model_id(hint)
            if llm is not None:
                logger.info("子任务按指定模型配模 task=%s model_id=%s", item.task_id, hint[:8])
                return llm
            logger.info("子任务指定模型不可用，继续回退 task=%s reason=%s", item.task_id, reason)

        tier = str(getattr(item, "model_tier", "") or "").strip()
        if not tier:
            return self._fallback_to_identity_tier(identity) or self.host.llm
        try:
            return LanguageModelService.get_chat_model_by_tier(tier)
        except Exception:
            fallback = self._fallback_to_identity_tier(identity, exclude=tier)
            if fallback is not None:
                return fallback
            logger.warning("子任务按档位实例化失败 tier=%s，回退 host llm", tier, exc_info=True)
            return self.host.llm

    def _fallback_to_identity_tier(self, identity, *, exclude: str = ""):
        """身份档位兜底：命令官档位取不到时，用该 Agent 配置的档位再试一次。"""
        if identity is None:
            return None
        tier = str(getattr(identity, "model_tier", "") or "").strip()
        if not tier or tier == exclude:
            return None
        try:
            from internal.service.language_model_service import LanguageModelService

            return LanguageModelService.get_chat_model_by_tier(tier)
        except Exception:
            logger.warning("子代理身份档位实例化失败 tier=%s", tier, exc_info=True)
            return None

    def _resolve_tools_for_item(self, item: TaskPlanItem) -> list:
        """子任务自检索：按子任务描述解析工具（与主 Agent 基线工具合并）。

        解析器由上层注入，复用主链路的工具选择（ToolSelectorService，关键词优先、
        LLM 兜底）与挂载链路（RuntimeToolMountService）。未注入或解析失败时回退
        host.tools，保证子任务始终有基线工具可用。
        """
        base_tools = self.host.tools or []
        resolver = getattr(self.host, "subtask_tool_resolver", None)
        if resolver is None:
            return base_tools
        try:
            resolved = resolver(item)
            if resolved:
                return list(resolved)
        except Exception:
            logger.warning("子任务工具自检索失败，回退基线工具集", exc_info=True)
        return base_tools

    def execute(self, item: TaskPlanItem, context: dict | None = None) -> dict:
        self._started_at = time.monotonic()
        try:
            identity = self._resolve_subagent_identity(item)
            identity_tools = (
                list(getattr(identity, "runtime_tools", None) or [])
                if identity is not None
                else []
            )
            # App 配了工具/知识库/工作流时以它为严格边界；否则回退子任务自检索
            resolved_tools = identity_tools or self._resolve_tools_for_item(item)
            # 写回工具名（item.tools 是名称列表），使 SSE 展示与实际执行一致
            tool_names = [
                getattr(tool, "name", "")
                for tool in resolved_tools
                if getattr(tool, "name", "")
            ]
            if tool_names:
                item.tools = tool_names
            self.sse_queue.put(
                MultiAgentExecutor._subtask_running_sse(
                    item,
                    self.conversation_id,
                    self.message_id,
                )
            )
            self._mark_task_running(item)
            self._emit_agent_progress(item, status=ProgressStatus.RUNNING)

            def _event_emitter_with_activity(thought: AgentThought) -> None:
                if self.host.subtask_registry is not None:
                    # 按子任务取消：只停当前任务（ZCode TaskStop 语义），
                    # 不影响同轮其它子代理。标记由 API 进程写 Redis，这里带节流读取。
                    try:
                        if self.host.subtask_registry.is_task_cancelled(
                            self.message_id, item.task_id
                        ):
                            raise SubtaskCancelledError(
                                f"子任务已取消: {item.task_id}"
                            )
                    except SubtaskCancelledError:
                        raise
                    except Exception:
                        logger.debug("检查子任务取消标记失败", exc_info=True)
                    try:
                        self.host.subtask_registry.mark_activity(
                            self.message_id,
                            item.task_id,
                        )
                    except Exception:
                        pass
                # 技术面：全量落库（管理端/调试面）
                self.host.collected_thoughts.append(thought)
                # 用户面：进度事件 + **用户可交互事件**（审批/记忆确认卡片）外发；
                # 其余原始事件（子代理正文、CoT、工具技术细节）不外发，避免污染主流。
                # 历史缺陷：只放行进度事件时，子代理内的 tool_confirmation_required 被
                # 静默丢弃 → 沙箱等高风险工具触发的审批卡片不弹，用户只看到「确认机制
                # 不可用，已阻止执行」。
                if is_user_interactive_thought(thought):
                    sse = MultiAgentExecutor._progress_sse(
                        thought, self.conversation_id, self.message_id
                    )
                    if sse:
                        self.sse_queue.put(sse)
                    return
                if not is_progress_thought(thought):
                    return
                stamped = stamp_agent_progress(
                    thought,
                    agent_id=item.task_id,
                    agent_name=item.agent_name or item.title,
                )
                sse = MultiAgentExecutor._progress_sse(
                    stamped, self.conversation_id, self.message_id
                )
                if sse:
                    self.sse_queue.put(sse)

            sub_llm = self._resolve_llm_for_item(item, identity)
            # 子任务推理强度：子任务显式档位优先，否则继承计划级档位（宿主配置）
            from internal.service.language_model_service import apply_reasoning_effort

            apply_reasoning_effort(
                sub_llm,
                str(getattr(item, "reasoning_effort", "") or "")
                or str(getattr(self.host.agent_config, "reasoning_effort", "") or "medium"),
            )
            task_executor = AgentTaskExecutor(
                agent_class=self.host.agent_class,
                agent_config=self.host.agent_config,
                tools=resolved_tools,
                llm=sub_llm,
                history=self.host.history or [],
                query=(
                    f"{getattr(self.host, 'attachment_text', '')}\n\n"
                    f"{item.description or self.host.query}"
                    if getattr(self.host, "attachment_text", "")
                    else (item.description or self.host.query)
                ),
                image_urls=getattr(self.host, "image_urls", None) or [],
                long_term_memory=self.host.long_term_memory,
                user_memory=self.host.user_memory,
                user_goals=self.host.user_goals,
                turn_context_sections=getattr(self.host, "turn_context_sections", None) or [],
                event_emitter=_event_emitter_with_activity,
                extra_tool_provider=getattr(self.host, "extra_tool_provider", None),
                identity=identity,
                is_subagent=True,
            )
            if getattr(item, "model_id_hint", ""):
                if context is None:
                    context = {}
                context["model_id_hint"] = item.model_id_hint
            result = task_executor.execute(item, context=context)
            if self.host.subtask_registry is not None:
                try:
                    self.host.subtask_registry.mark_activity(
                        self.message_id,
                        item.task_id,
                    )
                except Exception:
                    pass
            self.sse_queue.put(
                MultiAgentExecutor._subtask_completed_sse(
                    item,
                    result,
                    self.conversation_id,
                    self.message_id,
                )
            )
            errors = list(result.get("errors") or [])
            self._mark_task_completed(item, result)
            self._emit_agent_progress(
                item,
                status=ProgressStatus.ERROR if errors else ProgressStatus.SUCCESS,
                text=self._result_preview(result),
            )
            return result
        except SubtaskCancelledError as e:
            # 只终止当前子代理：落 cancelled（不是 failed），其它子任务继续。
            logger.info("子任务按用户请求取消 task=%s", item.task_id)
            self._emit_agent_progress(item, status=ProgressStatus.CANCELLED)
            self._mark_task_cancelled(item, str(e))
            result = {
                "agent_id": item.agent_id or item.task_id,
                "task_id": item.task_id,
                "answer": "",
                "errors": [],
                "warnings": ["subtask_cancelled"],
                "confidence": 0,
                "cancelled": True,
            }
            self.sse_queue.put(
                MultiAgentExecutor._subtask_completed_sse(
                    item,
                    result,
                    self.conversation_id,
                    self.message_id,
                )
            )
            return result
        except Exception as e:  # noqa: BLE001
            logger.warning("子任务执行失败: %s", e, exc_info=True)
            result = {
                "agent_id": item.agent_id or item.task_id,
                "task_id": item.task_id,
                "answer": "",
                "errors": ["agent_execution_failed"],
                "warnings": [],
                "confidence": 0,
            }
            self.sse_queue.put(
                MultiAgentExecutor._subtask_completed_sse(
                    item,
                    result,
                    self.conversation_id,
                    self.message_id,
                )
            )
            self._emit_agent_progress(item, status=ProgressStatus.ERROR)
            self._mark_task_failed(item, str(e))
            return result

    # ------------------------------------------------------------------
    # task_session 投影（失败只记日志，不影响执行）
    # ------------------------------------------------------------------
    def _task_service(self):
        from internal.extension.database_extension import db as _db
        from internal.service.task_session_service import TaskSessionService

        return TaskSessionService(db=_db)

    def _task_ids(self):
        return uuid.UUID(self.conversation_id), uuid.UUID(self.message_id)

    def _mark_task_running(self, item) -> None:
        try:
            root_id, message_id = self._task_ids()
            self._task_service().mark_running(
                root_id,
                message_id,
                str(item.task_id),
                agent_id=str(getattr(item, "agent_id", "") or "")[:64],
                agent_name=str(
                    getattr(item, "agent_name", "") or getattr(item, "title", "") or ""
                )[:128],
            )
        except Exception:
            logger.debug("task_session running 更新失败", exc_info=True)

    def _mark_task_completed(self, item, result: dict) -> None:
        try:
            root_id, message_id = self._task_ids()
            service = self._task_service()
            service.mark_completed(
                root_id,
                message_id,
                str(item.task_id),
                summary=self._result_preview(result),
                result=result,
                tokens=int(result.get("total_token_count") or 0),
                cost=float(result.get("total_price") or 0),
            )
            elapsed = time.monotonic() - getattr(self, "_started_at", time.monotonic())
            self._maybe_promote_long_task(item, result, service, root_id, message_id, elapsed)
        except Exception:
            logger.debug("task_session completed 更新失败", exc_info=True)

    def _maybe_promote_long_task(
        self, item, result, service, root_id, message_id, elapsed: float
    ) -> None:
        """长任务（>60s）自动提升为子会话；已提升的追加结果供回看。"""
        tasks = service.list_tasks(root_id, message_id)
        task_meta = next(
            (row for row in tasks if row["task_id"] == str(item.task_id)), None
        )
        if task_meta is None:
            return
        if not task_meta.get("child_conversation_id") and elapsed >= 60:
            service.detach(root_id, uuid.UUID(task_meta["id"]))
            task_meta = next(
                (
                    row
                    for row in service.list_tasks(root_id, message_id)
                    if row["id"] == task_meta["id"]
                ),
                task_meta,
            )
        if task_meta.get("child_conversation_id"):
            task = service.get_task(root_id, uuid.UUID(task_meta["id"]))
            if task is not None:
                service.append_result_to_child(
                    task,
                    result,
                    description=str(getattr(item, "description", "") or ""),
                )

    def _mark_task_failed(self, item, reason: str) -> None:
        try:
            root_id, message_id = self._task_ids()
            self._task_service().mark_failed(
                root_id, message_id, str(item.task_id), reason
            )
        except Exception:
            logger.debug("task_session failed 更新失败", exc_info=True)

    def _mark_task_cancelled(self, item, reason: str) -> None:
        try:
            root_id, message_id = self._task_ids()
            self._task_service().mark_cancelled(
                root_id, message_id, str(item.task_id), reason
            )
        except Exception:
            logger.debug("task_session cancelled 更新失败", exc_info=True)

    @staticmethod
    def _result_preview(result: dict) -> str:
        """子任务结果摘要（卡片完成态的明细行，超长截断）。"""
        answer = str(result.get("answer") or "").strip().replace("\n", " ")
        if not answer:
            return ""
        if len(answer) <= _AGENT_PREVIEW_LIMIT:
            return answer
        return answer[:_AGENT_PREVIEW_LIMIT] + "…"
