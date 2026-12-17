import json
import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.core.backend_privacy import neutralize_tool_name
from internal.entity.execution_orchestration_entity import (
    TaskPlan,
    TaskPlanItem,
)
from internal.entity.orchestrator_entity import ExecutionMode
from internal.lib.runtime_context import run_in_app_context
from internal.service.agent_task_executor import AgentTaskExecutor
from internal.service.execution_coordinator_service import (
    ExecutionCoordinatorService,
    resolve_escalation_policy_service,
)

logger = logging.getLogger(__name__)

# SSE 队列中用于区分结果/异常/普通 SSE 的标记
_RESULT_MARKER = "__single_agent_result__"
_ERROR_MARKER = "__single_agent_error__"
_SENTINEL = "__single_agent_stop__"

# 工具名 → 用户能看懂的动作描述（心跳播报用）。
# 只收录「耗时长且用户会等」的工具；未命中的工具回退为通用描述，
# 不要把内部工具名直接抛给用户（对齐「禁止把内部术语抛给用户」规范）。
_ACTIVITY_LABELS = {
    "text_to_image": "正在生成图片",
    "qwen_image_text_to_image": "正在生成图片",
    "qwen_image_edit": "正在处理图片",
    "qwen_image_edit_2509": "正在处理图片",
    "vision_analyze": "正在看图",
    "render_video": "正在渲染视频",
    "create_talking_video": "正在生成口播视频",
    "video_finish": "正在精修成片",
    "video_trim": "正在剪辑视频",
    "video_concat": "正在拼接视频",
    "video_subtitle": "正在加字幕",
    "export_document": "正在生成文件",
    "read_document": "正在读文件",
    "edit_document": "正在改文件",
    "web_search": "正在联网检索",
    "search_knowledge_base": "正在查知识库",
    "browser_action": "正在操作浏览器",
    "computer_action": "正在操作电脑",
    "execute_code": "正在运行代码",
    "os_file_task": "正在处理本机文件",
    "transcribe": "正在转写音频",
    "tts_speak": "正在合成语音",
}


def _remember_activity(activity: dict, thought, event_name: str) -> None:
    """记录最近一次「耗时的工具动作」，供心跳播报。

    只在工具有名字且能映射到可读描述时更新，避免把内部工具名暴露给用户；
    起始时间随动作切换重置，心跳据此算出「已等多久」。
    """
    if event_name not in (
        QueueEvent.AGENT_ACTION.value,
        QueueEvent.AGENT_PROGRESS.value,
        QueueEvent.AGENT_THOUGHT.value,
    ):
        return
    tool_name = str(getattr(thought, "tool", "") or "").strip()
    if not tool_name:
        return
    label = _ACTIVITY_LABELS.get(tool_name)
    if not label:
        return
    if activity.get("label") != label:
        activity["label"] = label
        activity["since"] = time.monotonic()


def _remember_clarification(state: dict, thought) -> None:
    """记录主动澄清的问题文本，供「澄清轮次没有最终回答」时充当正文。

    澄清是「停下来问用户」的终态：模型不会产出 answer，而界面同时展示了澄清卡。
    若正文再落到「未获得有效回答」这类内部黑话，用户看到的是「问你问题 + 答不出」，
    互相矛盾（2026-12-04 AB 实测）。
    """
    if str(getattr(thought, "tool", "") or "").strip() != "request_clarification":
        return
    tool_input = getattr(thought, "tool_input", None)
    if not isinstance(tool_input, dict):
        return
    progress = tool_input.get("progress")
    if not isinstance(progress, dict):
        return
    narration = progress.get("narration") or {}
    question = str((narration or {}).get("question") or "").strip()
    if not question:
        user_action = progress.get("user_action") or narration.get("user_action") or {}
        if isinstance(user_action, dict):
            question = str(user_action.get("question") or "").strip()
    if question:
        state["question"] = question


def _format_activity(activity: dict) -> str:
    """把当前动作渲染成一句可读进度（无动作时返回空串）。"""
    label = str(activity.get("label") or "")
    if not label:
        return ""
    # 注意：since 允许为 0（time.monotonic() 起点），不能用 truthiness 判断
    since = activity.get("since")
    waited = int(time.monotonic() - float(since)) if since is not None else 0
    if waited < 60:
        return f"{label}，请稍等…"
    minutes, seconds = divmod(waited, 60)
    if minutes < 10:
        return f"{label}，已等 {minutes} 分 {seconds:02d} 秒（这类任务通常要 1-3 分钟）"
    return f"{label}，已等 {minutes} 分钟，还在跑，可以继续等或点停止"


@dataclass
class SingleAgentExecutor:
    """单智能体执行器：将单个 Agent 任务经 ``ExecutionCoordinatorService`` 统一编排。

    覆盖 ``single_agent`` / ``single_agent_with_tools`` / ``deep_thinking`` 三种模式，
    通过构造单条 ``TaskPlanItem`` 走协调器的 single_shot（或 deep_thinking 顺序）路径，
    使其与 multi_agent 路径共享同一套编排与容错能力。

    改造说明：
    - 通过 ``AgentTaskExecutor.event_emitter`` 回调把 ``AgentThought`` 实时推到队列
    - 在子线程中调用 ``coordinator.execute()``，主线程实时 ``yield`` SSE
    - 任务完成后仍发主 thought / message 兼容旧协议，并补一个 ``agent_end`` 收尾事件
    """

    agent_class: type
    agent_config: object = None
    tools: list = field(default_factory=list)
    llm: object = None
    history: list = field(default_factory=list)
    query: str = ""
    # 本轮用户图片输入，透传给 AgentTaskExecutor 拼进首条 HumanMessage
    image_urls: list = field(default_factory=list)
    # 非图片附件（音频/视频/文档）转成的文字块：拼在用户 query 之前一并交给 Agent。
    # 与 DirectAnswerExecutor.attachment_text 同源（都由 attachment_digest 产出），
    # 保证「直答能读到的附件，Agent 模式也读得到」。
    attachment_text: str = ""
    long_term_memory: str = ""
    user_memory: str = ""
    # 活跃用户长期目标（TurnContext 独立 section；非用户入口由 TurnContext 策略过滤）
    user_goals: str = ""
    # 本轮扩展动态来源 section（待办/日程/后台任务/主动动态/工作台）
    turn_context_sections: list = field(default_factory=list)
    # 收集流式期间的 AgentThought 对象，供外层持久化（修复 reload 丢失根因）
    collected_thoughts: list = field(default_factory=list)
    # 子任务实时状态注册表（Hermes /agents 实时状态对齐）
    subtask_registry: object = None
    cancel_token: object = None
    plan_repairer: object = None
    # 申请追加工具的 provider：(query, reason, current_tools) -> (说明文本, 新工具列表)。
    extra_tool_provider: object = None
    # 从断点续跑：仅执行一次 agent.resume()，不注入新的用户输入
    resume: bool = False
    # 外部事件注入通道（子代理）：由宿主接线时挂到 SubagentHostContext.event_emitter。
    # 只允许注入「已带 agent_id 的进度事件」，原始子代理 thought 不直接转发，
    # 避免子代理的工具步骤在主消息里串台成主智能体步骤。
    _live_event_emitter: object = None

    def push_external_thought(self, thought) -> None:
        """把子代理构造的进度事件并入本轮实时 SSE（线程安全：入队由 emitter 保证）。"""
        emitter = getattr(self, "_live_event_emitter", None)
        if not callable(emitter):
            return
        try:
            emitter(thought)
        except Exception:
            logger.debug("子代理进度事件注入失败", exc_info=True)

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
        try:
            plan = self._build_plan(query, execution_mode)
            if self.subtask_registry is not None and self.cancel_token is not None:
                try:
                    self.subtask_registry.register_cancel_token(message_id, self.cancel_token)
                except Exception:
                    logger.debug("注册取消令牌失败", exc_info=True)

            # 「任务拆解」卡单一生产者 = todo 工具（见 user_progress 的 plan 系列构造）。
            # 指挥官计划不再发静态 plan 快照：其步骤没有状态跟踪，只会永远停在
            # 「待执行」，与真实完成度脱节（2026-10-12 缺陷），且与 todo 镜像形成
            # 两张卡的平行机制。

            # 通过线程 + queue.Queue 让 coordinator.execute() 在后台执行，
            # 主线程实时消费 agent.stream() 产出的 AgentThought 并 yield SSE
            sse_queue: "queue.Queue[Any]" = queue.Queue()
            # 跟踪是否已通过流式发送了 answer（避免 _message_sse 重复累加）
            stream_state = {"has_streamed_answer": False}
            # 跟踪本轮是否发起过「主动澄清」：澄清轮次模型不会产出最终回答（它在等用户
            # 补充信息），final_answer 因此为空。此前直接落到「单智能体执行完成，但未获得
            # 有效回答」这句内部黑话上（2026-12-04 AB 实测：请假申请场景用户看到这句，
            # 而澄清卡其实已经完整问了「请几天、什么理由」）——这里记住澄清问题，
            # 让它成为该轮的正文，与澄清卡一致。
            clarification_state = {"question": ""}

            # 跟踪「当前在做什么」，供长任务心跳播报可读进度。
            # 实测（2026-11-30 生产）：生图任务 135s 期间首屏只有空白 +
            # 「系统自动化任务执行中」这种内部黑话，用户不知道还要等多久、
            # 也不知道在等什么。记下最近一次工具动作与起始时间，心跳就能
            # 播报「正在生成图片，已等 1 分 20 秒」。
            activity = {"label": "", "since": 0.0}

            def _event_emitter(thought: AgentThought) -> None:
                """AgentTaskExecutor 的实时回调：把 thought 转 SSE 并放入队列。"""
                try:
                    # 收集 thought 对象供外层持久化（修复 reload 丢失根因）
                    self.collected_thoughts.append(thought)
                    # 检测是否是携带 answer 的 AGENT_MESSAGE 事件（流式 token）
                    event_name = getattr(thought, "event", "") or ""
                    if hasattr(event_name, "value"):
                        event_name = event_name.value
                    if (
                        event_name == QueueEvent.AGENT_MESSAGE.value
                        and getattr(thought, "answer", "")
                    ):
                        stream_state["has_streamed_answer"] = True
                    _remember_clarification(clarification_state, thought)
                    _remember_activity(activity, thought, event_name)
                    sse = self._thought_to_realtime_sse(thought, conversation_id, message_id)
                    if sse:
                        sse_queue.put(sse)
                except Exception:
                    logger.debug("实时 SSE 转换失败", exc_info=True)

            # 挂上实时通道：子代理（spawn_subagent）的进度事件经此并入本轮 SSE
            self._live_event_emitter = _event_emitter

            def _run_coordinator() -> None:
                try:
                    executor = AgentTaskExecutor(
                        agent_class=self.agent_class,
                        agent_config=self.agent_config,
                        tools=self.tools or [],
                        llm=self.llm,
                        history=self.history or [],
                        query=(
                            f"{self.attachment_text}\n\n{query}"
                            if self.attachment_text
                            else query
                        ),
                        image_urls=self.image_urls or [],
                        long_term_memory=self.long_term_memory,
                        user_memory=self.user_memory,
                        user_goals=self.user_goals,
                        turn_context_sections=self.turn_context_sections,
                        event_emitter=_event_emitter,
                        extra_tool_provider=self.extra_tool_provider,
                        resume=self.resume,
                    )
                    coordinator = ExecutionCoordinatorService(
                        executor=executor,
                        cancel_token=self.cancel_token,
                        subtask_registry=self.subtask_registry,
                        request_id=message_id,
                        plan_repairer=self.plan_repairer,
                        escalation_policy_service=resolve_escalation_policy_service(),
                    )
                    results = coordinator.execute(plan)
                    sse_queue.put((_RESULT_MARKER, results))
                except Exception as e:  # noqa: BLE001
                    sse_queue.put((_ERROR_MARKER, e))
                finally:
                    sse_queue.put(_SENTINEL)

            # run_in_app_context：进入 app 上下文并在退出时归还 session
            # （自建线程不在 HTTP teardown / Celery after_return 的回收范围内）。
            thread = threading.Thread(
                target=run_in_app_context(_run_coordinator), daemon=True
            )
            thread.start()

            results = None
            cancelled = False
            last_keepalive_at = time.monotonic()
            while True:
                # 用户停止：不依赖「下一个事件到达」才收口（图收尾/上游关闭偶发阻塞时
                # 下一事件可能很久不到），这里以 0.25s 粒度主动检查停止令牌。
                if self.cancel_token is not None and self.cancel_token.is_cancelled():
                    cancelled = True
                    logger.info(
                        "single_agent 已按停止请求结束 SSE: message_id=%s", message_id
                    )
                    break
                try:
                    item = sse_queue.get(timeout=0.25)
                except queue.Empty:
                    # 长任务（如本机文件操作 preview）执行期间持续输出心跳，
                    # 避免 SSE 空闲超时把连接杀掉，也避免前端误以为流已中断。
                    now = time.monotonic()
                    if now - last_keepalive_at >= 15:
                        last_keepalive_at = now
                        yield self._keepalive_sse(
                            conversation_id, message_id, activity=activity
                        )
                    continue
                if item is _SENTINEL:
                    break
                if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str) and item[0].startswith("__"):
                    marker, payload = item
                    if marker == _RESULT_MARKER:
                        results = payload
                    elif marker == _ERROR_MARKER:
                        raise payload
                    continue
                # 普通 SSE 字符串，实时下发
                if isinstance(item, str):
                    yield item

            # coordinator 执行完毕，发 billing + 主 thought + message
            # （用户已停止时跳过：结果可能不完整，且停止轮不追加正文/计费明细）
            if results and not cancelled:
                final_answer = ""
                for result in results:
                    token_usage = (result.metadata or {}).get("token_usage") or {}
                    if token_usage:
                        # 直接构造 BillingUsageDelta 用于 SSE 事件，不再创建独立 aggregator
                        # 外层 assistant_agent_service 的 billing_aggregator 负责累计与扣费
                        from internal.entity.billing_metering_entity import (
                            BillingEventType,
                            BillingUsageDelta,
                        )
                        input_tokens = token_usage.get("prompt_tokens", 0) or 0
                        output_tokens = token_usage.get("completion_tokens", 0) or 0
                        cached_input_tokens = token_usage.get("cached_input_tokens", 0) or 0
                        total_tokens = max(input_tokens, 0) + max(output_tokens, 0)
                        delta_credits = int(total_tokens / 1000)
                        billing_delta = BillingUsageDelta(
                            event_type=BillingEventType.DELTA.value,
                            task_id=message_id,
                            source_type="model",
                            source_name="single_agent",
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
                            },
                        )
                        yield f"event: {BillingEventType.DELTA.value}\ndata:{json.dumps(billing_delta.to_sse())}\n\n"
                    # 主 thought 事件（兼容前端旧协议，将真实 answer 作为 observation）
                    yield self._thought_sse(result, conversation_id, message_id)
                    if result.answer:
                        final_answer = result.answer

                if not final_answer:
                    final_answer = self._pick_answer(results)
                # 澄清轮次没有最终回答：用澄清问题本身当正文，避免「但未获得有效回答」
                # 这种内部黑话与已展示的澄清卡互相打架（2026-12-04 AB 实测缺陷）。
                if not final_answer:
                    final_answer = str(clarification_state.get("question") or "").strip()
                # 如果已通过流式发送了 answer，不再发完整 answer 的 _message_sse（避免前端重复累加）
                # 仅在未流式发送（例如 tool_calls 场景或 LLM 返回空）时发 _message_sse 兜底
                if not stream_state["has_streamed_answer"]:
                    yield self._message_sse(final_answer, conversation_id, message_id)

            # 收尾事件：让前端明确知道 Agent 执行结束
            yield self._agent_end_sse(conversation_id, message_id)
        except Exception as e:
            logger.warning("SingleAgentExecutor 执行失败: %s", e, exc_info=True)
            yield self._fallback_sse(conversation_id, message_id)
            # 补发 AGENT_END 事件，让前端能识别流结束
            yield self._agent_end_sse(conversation_id, message_id)

    @staticmethod
    def _keepalive_sse(
        conversation_id: str,
        message_id: str,
        activity: dict | None = None,
    ) -> str:
        """长任务执行期间的进度心跳，让前端知道任务仍在运行、还在等什么。

        ``activity`` 承载最近一次耗时工具的**可读描述**（见 ``_ACTIVITY_LABELS``）。
        实测（2026-11-30 生产）：生图任务 135 秒里首屏只显示「系统自动化任务
        执行中」这类内部黑话，用户既不知道在等什么、也不知道还要多久，
        只能猜测是不是卡死。有具体动作时播报「正在生成图片，已等 1 分 20 秒」，
        用户才敢继续等。
        """
        text = _format_activity(activity or {})
        if not text:
            # 没有任何工具动作可播报（纯模型推理阶段）：说明还在思考，
            # 不用内部术语。
            text = "正在整理思路，马上开始动手…"
        payload = {
            "id": message_id,
            "event": QueueEvent.AGENT_THOUGHT.value,
            "thought": text,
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

    def _build_plan(self, query, execution_mode) -> TaskPlan:
        mode = execution_mode or ExecutionMode.SINGLE_AGENT.value
        item = TaskPlanItem(
            task_id="single_agent_task",
            title="单智能体任务",
            description=query,
            execution_order=0,
            reasoning_effort=str(getattr(self.agent_config, "reasoning_effort", "") or ""),
        )
        return TaskPlan(
            original_query=query,
            items=[item],
            execution_mode=mode,
            reason="single_agent_via_coordinator",
            reasoning_effort=str(getattr(self.agent_config, "reasoning_effort", "") or "medium"),
        )

    @staticmethod
    def _pick_answer(results) -> str:
        for result in results:
            if getattr(result, "answer", ""):
                return result.answer
        return ""

    @staticmethod
    def _thought_to_realtime_sse(thought: AgentThought, conversation_id: str, message_id: str):
        """把 ``AgentThought`` 实时转为 SSE 字符串。

        - ``AGENT_MESSAGE``：实时转发（LLM 流式 token），让前端能看到逐字输出
          answer 字段携带 chunk 文本，前端 chat-stream.ts 会累加到 message.answer
        - ``AGENT_PROGRESS``：用户面任务进度（口语化步骤/智能体明细），**必须放行**：
          它对用户可见但 thought/observation/tool 可能全为空，若走下方「空事件过滤」
          会被静默丢弃，导致用户面完全看不到进度
        - 跳过 ``AGENT_END`` / ``PING``：``AGENT_END`` 由本执行器在末尾统一发出
        - 其余事件（如 ``agent_thought`` / ``agent_action`` / ``dataset_retrieval`` /
          ``long_term_memory_recall`` / ``deep_step`` / ``deep_complete`` / ``deep_artifact_created`` /
          ``tool_confirmation_required`` 等）实时转发
        """
        event_value = getattr(thought, "event", "") or ""
        if hasattr(event_value, "value"):
            event_value = event_value.value

        if event_value in (
            QueueEvent.AGENT_END.value,
            QueueEvent.PING.value,
        ):
            return None

        thought_text = getattr(thought, "thought", "") or ""
        observation = getattr(thought, "observation", "") or ""
        tool_name = getattr(thought, "tool", "") or ""
        tool_input = getattr(thought, "tool_input", {}) or {}
        answer = getattr(thought, "answer", "") or ""

        # AGENT_MESSAGE 事件：即使 thought_text 为空也转发（可能携带 token 统计）
        # AGENT_PROGRESS 事件：载荷在 tool_input.progress，故不参与「空事件过滤」
        # 其他事件：仅转发有内容的事件，避免空事件污染前端
        if event_value not in (
            QueueEvent.AGENT_MESSAGE.value,
            QueueEvent.AGENT_PROGRESS.value,
        ):
            if not (thought_text or observation or tool_name):
                return None

        # 对于 AGENT_MESSAGE：仅转发有 answer 内容的 chunk（跳过纯 token 统计的空 answer 事件）
        # 空 answer 的 AGENT_MESSAGE 由 coordinator 完成后统一处理（_thought_sse + _message_sse）
        if event_value == QueueEvent.AGENT_MESSAGE.value and not answer:
            return None

        payload = {
            "id": str(getattr(thought, "id", uuid.uuid4())),
            "thought": thought_text,
            "observation": observation,
            "tool": neutralize_tool_name(tool_name),
            "tool_input": tool_input if isinstance(tool_input, dict) else {},
            "confirmation_id": str(getattr(thought, "confirmation_id", "") or ""),
            "confirmation_status": str(getattr(thought, "confirmation_status", "") or ""),
            "execution_summary": str(getattr(thought, "execution_summary", "") or ""),
            # 确认卡风险等级/持久授权资格：SSE 白名单漏传会让前端按 high 兜底
            "risk_level": str(getattr(thought, "risk_level", "") or ""),
            "grantable": bool(getattr(thought, "grantable", False)),
            "answer": answer,
            "conversation_id": conversation_id,
            "message_id": message_id,
            "latency": float(getattr(thought, "latency", 0.0) or 0.0),
            "total_token_count": int(getattr(thought, "total_token_count", 0) or 0),
        }
        return f"event: {event_value}\ndata:{json.dumps(payload, ensure_ascii=False, default=str)}\n\n"

    @staticmethod
    def _thought_sse(result, conversation_id, message_id) -> str:
        """主 thought 事件：使用真实 answer 作为观察内容，task_id 仅作为辅助标识。"""
        payload = {
            "id": message_id,
            "thought": "single_agent_task",
            "observation": result.answer,
            "answer": result.answer,
            "conversation_id": conversation_id,
            "message_id": message_id,
            "latency": float((result.metadata or {}).get("latency") or 0.0),
            "total_token_count": int((result.metadata or {}).get("token_usage", {}).get("total_tokens") or 0),
        }
        return f"event: {QueueEvent.AGENT_THOUGHT.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _message_sse(final_answer, conversation_id, message_id) -> str:
        payload = {
            "answer": final_answer or "单智能体执行完成，但未获得有效回答。",
            "id": message_id,
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
        return f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _agent_end_sse(conversation_id, message_id) -> str:
        """显式收尾事件，让前端明确知道 Agent 执行结束。

        与路径 A (AppRuntimeService.stream_agent_events) 保持一致，
        解决 ``agent_end`` 在路径 B 中此前被跳过、前端无法识别完成的问题。
        """
        payload = {
            "id": message_id,
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
        return f"event: {QueueEvent.AGENT_END.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def _fallback_sse(conversation_id, message_id) -> str:
        payload = {
            "answer": "单智能体执行遇到问题，请稍后重试。",
            "id": message_id,
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
        return f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"
