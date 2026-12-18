import asyncio
import json
import logging
import re
import threading
import time
import uuid
from typing import Literal, Any, ClassVar

import tiktoken
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage, RemoveMessage, AIMessage
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langchain_core.messages import messages_to_dict
from langgraph.constants import END
from langgraph.graph import StateGraph
from langgraph.graph.state import CompiledStateGraph
from internal.core.agent.cancelable_stream import iterate_cancelable
from internal.core.agent.prefix_fingerprint import build_prefix_fingerprint
from internal.core.agent.prompt_cache import (
    apply_cache_breakpoint,
    supports_explicit_prompt_cache,
)
from internal.core.agent.turn_context import (
    build_turn_context_model,
    prepend_turn_context,
    strip_empty_memory_blocks,
)
from internal.security.tool_input_redaction import redact_tool_input
from internal.core.agent.entities.agent_entity import (
    AgentState,
    get_agent_system_prompt_template,
    get_max_iteration_response,
)
from internal.core.agent.entities.sandbox_policy_entity import SandboxPolicy
from internal.core.agent.entities.tool_policy_entity import ToolPolicy
from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.core.agent.execution_target_context import (
    reset_execution_target,
    set_execution_target,
)
from internal.core.agent.subagent_context import (
    reset_subagent_host,
    set_subagent_host,
)
from internal.core.agent.failure_policy import (
    MAX_REPEATED_ACTIONS,
    MAX_REPEATED_IDEMPOTENT_ACTIONS,
    MAX_TOOL_RETRIES,
    TOOL_RETRY_BASE_MS,
    TOOL_RETRY_CAP_MS,
    action_signature,
    classify_exception,
    classify_tool_payload,
    is_idempotent_tool_call,
    is_polling_tool_call,
    sleep_before_retry,
)
from internal.core.agent.retrieval_budget import (
    build_budget_exhausted_payload,
    evaluate_retrieval_budget,
    credit_retrieval_progress,
)
from internal.core.backend_privacy import build_blackbox_guidance
from internal.core.agent.retry_notifier import (
    reset_retry_notifier,
    set_retry_notifier,
)
from internal.core.agent.tool_output_stream import (
    reset_background_task_registrar,
    reset_tool_output_emitter,
    set_background_task_registrar,
    set_tool_output_emitter,
)
from internal.core.agent.user_progress import (
    PROGRESS_FIELD,
    ProgressStatus,
    build_memory_progress_thought,
    build_narration_cue,
    build_plan_final_snapshot,
    build_plan_stopped_snapshot,
    build_plan_progress_from_todo_result,
    build_thought_progress_thought,
    build_tool_call_display_payload,
    build_tool_display_payload,
    build_tool_progress_thought,
    parse_todo_tool_result,
    resolve_thought_event_id,
    resolve_tool_label,
)
from internal.core.agent.adapters.hermes.midturn_redirect import (
    consume_redirect as _consume_redirect,
    build_redirect_decision as _build_redirect_decision,
)
from internal.core.agent.usage_utils import normalize_usage_text
from internal.exception import FailException
from .base_agent import BaseAgent
from internal.core.language_model.entities.model_entity import ModelFeature
from internal.core.language_model.entities.model_entity import prune_message_images

logger = logging.getLogger(__name__)


# 单轮最多把几张工具截图提升为图片块：GUI/浏览器连续截图会迅速撑爆上下文，
# 2 张足够「看当前屏 + 看目标屏」，历史图由 prune_message_images 统一裁剪。
MAX_TOOL_IMAGES_PER_TURN = 2


def tool_identity_of(tool: Any) -> tuple[str, str]:
    """从工具对象读取标准标识 `(tool_id, source_type)`。

    审计流水按它归因（治理/统计/淘汰/观察期都用同一个 tool_id）。工具对象在
    构建时由 `internal.lib.tool_identity.stamp_tool_id` 注入；拿不到时返回空串，
    由审计侧退回 tool_name（旧行为），不阻断执行。
    """
    metadata = getattr(tool, "metadata", None)
    if not isinstance(metadata, dict):
        return "", ""
    tool_id = str(metadata.get("tool_id") or "").strip()
    if not tool_id or ":" not in tool_id:
        return "", ""
    return tool_id, tool_id.split(":", 1)[0]


def _confirmation_suspend_enabled() -> bool:
    """续跑/挂起功能开关（admin 全局控制配置优先、env 兜底、默认关）。

    读取失败一律视为关：保持既有「阻塞等待 + 超时按安全默认取消」语义不变。
    模块级函数（同 _consume_redirect）：便于测试替身与代理对象调用。
    """
    try:
        from internal.service.approval_resume_service import ApprovalResumeService

        return ApprovalResumeService().is_enabled()
    except Exception:
        logger.debug("读取审批挂起开关失败，按关闭处理", exc_info=True)
        return False


class FunctionCallAgent(BaseAgent):
    """基于函数/工具调用的智能体"""

    _PROMPT_ONLY_SKILL_LOADER_PREFIX: ClassVar[str] = "skill_prompt__"
    _CONFIRMATION_WAIT_SECONDS: ClassVar[int] = 600
    _CONFIRMATION_POLL_INTERVAL_SECONDS: ClassVar[float] = 1.0
    # 阶段 2b：续跑功能开启时，阻塞等待收窄为「短宽限」——弹窗出现后先给用户一次
    # 就地确认的机会，宽限内未决即登记挂起并结束本轮（释放 worker/流），
    # 由复活轨道在用户确认后以预授权续跑，绝不超时自动继续。
    _CONFIRMATION_SUSPEND_GRACE_SECONDS: ClassVar[float] = 30.0
    # 终端增量输出的回传节流（秒）：长命令 stdout/stderr 可能非常密集，
    # 每 0.5s 合并成一帧用户面进度（有界预览），避免 SSE/前端被刷爆。
    _TOOL_OUTPUT_THROTTLE_SECONDS: ClassVar[float] = 0.5

    def _build_agent(self) -> CompiledStateGraph:
        """构建LangGraph图结构编译程序"""
        # 1.创建图
        graph = StateGraph(AgentState)

        # 2.添加节点
        graph.add_node("preset_operation", self._preset_operation_node)
        graph.add_node("long_term_memory_recall", self._long_term_memory_recall_node)
        graph.add_node("llm", self._llm_node)
        graph.add_node("tools", self._tools_node)

        # 3.添加边，并设置起点和终点
        graph.set_entry_point("preset_operation")
        graph.add_conditional_edges("preset_operation", self._preset_operation_condition)
        graph.add_edge("long_term_memory_recall", "llm")
        graph.add_conditional_edges("llm", self._tools_condition)
        # 工具节点后继路由：正常回 LLM 继续；挂起（等待审批）时结束本轮
        graph.add_conditional_edges("tools", self._tools_after_condition)

        # 4.编译应用并返回（兼容 object.__new__ 构造的测试实例：agent_config 可能不存在）
        agent_config = getattr(self, "agent_config", None)
        if agent_config is not None and getattr(agent_config, "enable_checkpoint", False):
            from internal.core.agent.checkpointer import get_async_checkpointer

            checkpointer = get_async_checkpointer()
            if checkpointer is not None:
                agent = graph.compile(checkpointer=checkpointer)
                return agent
        agent = graph.compile()

        return agent

    @classmethod
    def _sanitize_sandbox_artifact_text(cls, content: str) -> str:
        """去除用户可见文本中的沙箱本地路径与伪下载链接。"""
        return SandboxPolicy.sanitize_sandbox_artifact_text(content)

    def _preset_operation_node(self, state: AgentState) -> AgentState:
        """预设操作，涵盖：输入审核、数据预处理、条件边等"""
        # 1.获取审核配置与用户输入query
        review_config = self.agent_config.review_config
        query = state["messages"][-1].content

        # 2.检测是否开启审核配置
        if review_config["enable"] and review_config["inputs_config"]["enable"]:
            contains_keyword = any(keyword in query for keyword in review_config["keywords"])
            # 3.如果包含敏感词则执行后续步骤
            if contains_keyword:
                preset_response = review_config["inputs_config"]["preset_response"]
                self.agent_queue_manager.publish(state["task_id"], AgentThought(
                    id=uuid.uuid4(),
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_MESSAGE.value,
                    thought=preset_response,
                    message=messages_to_dict(state["messages"]),
                    answer=preset_response,
                    latency=0,
                ))
                self.agent_queue_manager.publish(state["task_id"], AgentThought(
                    id=uuid.uuid4(),
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_END.value,
                ))
                return {"messages": [AIMessage(preset_response)]}

        return {"messages": []}

    def _turn_context_entry_kind(self) -> str:
        """本轮 TurnContext 的入口类型（决定 ConversationProfile 的 section 过滤）。"""
        from internal.core.agent.conversation_profiles import (
            entry_kind_for_invoke_from,
        )

        raw = getattr(
            self.agent_config.invoke_from,
            "value",
            self.agent_config.invoke_from,
        ) or ""
        return entry_kind_for_invoke_from(str(raw))

    def _long_term_memory_recall_node(self, state: AgentState) -> AgentState:
        """长期记忆召回节点"""
        # 1.根据传递的智能体配置判断是否需要召回长期记忆
        long_term_memory = ""
        user_memory = state.get("user_memory", "") or ""
        if self.agent_config.enable_long_term_memory:
            long_term_memory = state["long_term_memory"]
            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                id=uuid.uuid4(),
                task_id=state["task_id"],
                event=QueueEvent.LONG_TERM_MEMORY_RECALL.value,
                observation=long_term_memory,
            ))
            # 用户面进度：记忆召回也属于用户可见的任务步骤。
            # 子代理只把记忆用于推理，不再推一条「我记得你…」——主代理已有一条，
            # 两条重复会让用户以为系统重复记忆（2026-11-02 实测）。
            if not getattr(self.agent_config, "is_subagent", False):
                memory_progress = build_memory_progress_thought(
                    task_id=state["task_id"],
                    memory_text=user_memory,
                    long_term_memory=long_term_memory,
                )
                # None = 没有任何可展示的记忆条目（召回判定门判 none / 空召回）：
                # 不发进度帧，否则前端会显示「已回忆相关信息」而正文没用到记忆。
                if memory_progress is not None:
                    self.agent_queue_manager.publish(state["task_id"], memory_progress)

        # 2.构建预设消息列表：system 只保留**每轮不变**的内容（身份模板 + preset + 黑盒）。
        # 记忆与当前时间移到当前用户消息（见 _build_turn_context）：它们每轮都会变，
        # 放在 system 会让其后所有历史消息落在变化前缀之后，provider 前缀缓存无法跨轮命中。
        tools_available = (
            ModelFeature.TOOL_CALL.value in (getattr(self.llm, "features", None) or [])
            and hasattr(self.llm, "bind_tools")
            and len(self.agent_config.tools) > 0
        )
        prompt_template_key = (
            "agent_system_prompt_template"
            if tools_available
            else "agent_system_prompt_template_no_tools"
        )
        system_prompt = strip_empty_memory_blocks(
            get_agent_system_prompt_template(prompt_template_key).format(
                preset_prompt=self.agent_config.preset_prompt,
                long_term_memory="",
                user_memory="",
            )
        )
        system_message = SystemMessage(
            system_prompt
            + "\n\n"
            # 所有 Agent（主/子/App/OpenAPI/微信）统一黑盒约束，
            # 防止把模型/供应商/内部工具名写进用户可见回答。
            + build_blackbox_guidance()
        )
        # Anthropic 协议必须显式加 cache_control 才会命中；OpenAI/DeepSeek 自动缓存。
        if supports_explicit_prompt_cache(self.llm):
            system_message = apply_cache_breakpoint(system_message)
        preset_messages = [system_message]

        # 3.将短期历史消息添加到消息列表中
        history = state["history"]
        if isinstance(history, list) and len(history) > 0:
            # 4.校验历史消息是不是复数形式，也就是[人类消息, AI消息, 人类消息, AI消息, ...]
            if len(history) % 2 != 0:
                self.agent_queue_manager.publish_error(state["task_id"], "智能体历史消息列表格式错误")
                logging.exception(
                    f"智能体历史消息列表格式错误, len(history)={len(history)}, history={json.dumps(messages_to_dict(history), ensure_ascii=False, default=str)}"
                )
                raise FailException("智能体历史消息列表格式错误")
            # 5.拼接历史消息
            preset_messages.extend(history)

        # 6.拼接当前用户的提问信息：记忆/目标与时间统一由 TurnContext 放在本轮
        # 用户消息里，使 system + history 成为稳定前缀（缓存命中的前提）。
        human_message = state["messages"][-1]
        turn_context = build_turn_context_model(
            long_term_memory=long_term_memory,
            user_memory=user_memory,
            user_goals=str(state.get("user_goals") or ""),
            entry_kind=self._turn_context_entry_kind(),
            extra_sections=state.get("turn_context_sections") or [],
        )
        preset_messages.append(
            HumanMessage(
                content=prepend_turn_context(
                    human_message.content,
                    turn_context.render(),
                )
            )
        )

        # 7.处理预设消息：**清空上一轮遗留的消息**，只保留本轮（系统提示 + 历史 + 当前提问）。
        #
        # 2026-10-19 修复（成本事故）：启用会话级 checkpoint 后（thread_id=conv:<id>），
        # 这里原来只 Remove 当前 human 消息、把 preset 追加进 state —— 而 state 是
        # 跨轮持久化的，于是每轮都往同一个 state 里再塞一份「系统提示 + 历史」，
        # 下一轮的 LLM 调用会把**之前所有轮**的消息（含工具调用与工具结果）一并发送。
        # 实测：单次调用 805 条消息 / 548k 字符 / ≈63.8 万 tokens，一条天气问答累计
        # 258 万 tokens（扣 2588 算力）。历史本该由 TokenBufferMemory 按预算裁剪后
        # 经 `history` 注入，不应在 checkpoint 里重复堆叠。
        #
        # REMOVE_ALL_MESSAGES 清空后重新写入本轮消息：同一轮内的工具循环不受影响，
        # 审批挂起-复活也不受影响（复活是 ainvoke(None) 从断点继续，不回退到本节点）。
        return {
            "messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *preset_messages],
            # 新的一轮从空待办开始：checkpoint 会带上轮的 todo_steps；不清理会让
            # 收尾快照把上一轮的计划重新发一遍（用户看到与本轮无关的“计划”卡）。
            "todo_steps": [],
            "todo_steps_updated": False,
            "clarification_pending": False,
            "narration_actions": [],
            "narration_revision": 0,
        }

    @staticmethod
    def _prompt_token_budget(model: Any = None) -> int:
        """单次 prompt 的 token 安全阀（admin `context_budget.prompt_safety_ratio`）。

        默认 60% 有效窗口：正常一轮（系统提示 + 工具清单 + 预算内历史 + 工具结果）
        远低于此值。它只在**单轮工具循环异常膨胀**时兜底，不是精度裁剪线——
        超限时保留系统提示与最近消息，不切断工具调用组。
        """
        try:
            from internal.core.context.budget import ContextBudget
            from internal.service.global_control_config_service import (
                GlobalControlConfigService,
            )

            cfg = GlobalControlConfigService.get_context_budget()
            budget = ContextBudget.from_model(model, config=cfg)
            ratio = int(cfg.get("prompt_safety_ratio") or 60)
            ratio = min(max(ratio, 30), 90)
            return max(int(budget.effective_window * ratio / 100), 4096)
        except Exception:
            return 60_000

    @staticmethod
    def _bound_prompt_messages(messages: list[Any], *, max_tokens: int) -> tuple[list[Any], bool]:
        """把发给模型的 prompt 限制在 max_tokens 内：**保留系统提示 + 最近消息**。

        不切断工具调用组：若保留区以 ToolMessage 开头（其对应的 AI tool_calls 已被裁掉），
        直接丢弃该条——孤立的工具结果会让上游 400（tool message without tool call）。

        Returns: (裁剪后的消息, 是否发生了裁剪)
        """
        if not messages:
            return messages, False
        from internal.core.memory.token_estimate import estimate_message_tokens

        size_of = estimate_message_tokens
        if sum(size_of(m) for m in messages) <= max_tokens:
            return messages, False

        head: list[Any] = [messages[0]] if isinstance(messages[0], SystemMessage) else []
        rest = messages[1:] if head else list(messages)
        kept: list[Any] = []
        used = sum(size_of(m) for m in head)
        for message in reversed(rest):
            size = size_of(message)
            if kept and used + size > max_tokens:
                break
            kept.append(message)
            used += size
        kept.reverse()
        # 丢弃开头的孤立 ToolMessage（其 AI tool_calls 已被裁掉）
        while kept and isinstance(kept[0], ToolMessage):
            kept.pop(0)
        if not kept:
            kept = [rest[-1]]
        return head + kept, True

    async def _stream_llm_with_context_recovery(
        self,
        llm: Any,
        messages: list[Any],
        *,
        state: AgentState,
    ):
        """模型上下文超窗时压缩一次并重试；其它异常原样抛出。

        参照 ZCode 的 reactive compaction：超窗不是任务失败，压缩后继续。
        只重试一次，避免在无法压缩时陷入循环。
        """
        try:
            async for chunk in llm.astream(messages):
                yield chunk
            return
        except Exception as exc:
            failure = classify_exception(exc)
            if failure.kind != "context_exceeded":
                raise
            compacted = self._compact_messages_for_context_recovery(messages, llm)
            if compacted is None:
                raise
            logger.warning(
                "模型上下文超窗，压缩后重试一次: before=%s after=%s",
                len(messages),
                len(compacted),
            )
            self.agent_queue_manager.publish(
                state["task_id"],
                build_thought_progress_thought(
                    task_id=state["task_id"],
                    event_id=uuid.uuid5(
                        uuid.NAMESPACE_URL, f"context-compact:{state['task_id']}"
                    ),
                    status=ProgressStatus.RUNNING,
                    text="上下文过长，正在压缩历史后继续",
                    source="context_compaction",
                ),
            )
            async for chunk in llm.astream(compacted):
                yield chunk

    def _compact_messages_for_context_recovery(
        self, messages: list[Any], llm: Any
    ) -> list[Any] | None:
        """压缩工具结果并按半预算裁剪；无法进一步压缩时返回 None。"""
        if not messages:
            return None
        try:
            from internal.core.context_compression import (
                compress_langchain_tool_messages,
            )

            compress_langchain_tool_messages(messages, protect_recent=0)
        except Exception:
            logger.debug("上下文超窗压缩工具结果失败（继续裁剪）", exc_info=True)
        budget = max(self._prompt_token_budget(llm) // 2, 4096)
        compacted, changed = self._bound_prompt_messages(messages, max_tokens=budget)
        return compacted if changed else None

    @staticmethod
    def _apply_tool_result_policy(messages: list[Any], agent_config: Any) -> list[Any]:
        """工具结果分档：结构压缩 or artifact 化（失败原样放行）。"""
        try:
            from internal.core.context.tool_policy import apply_tool_result_policy

            return apply_tool_result_policy(
                messages,
                conversation_id=getattr(agent_config, "conversation_id", None),
                message_id=getattr(agent_config, "message_id", None),
            )
        except Exception:
            logger.debug("工具结果分档失败，保留原文", exc_info=True)
            return messages

    @staticmethod
    def _microcompact_tool_results(messages: list[Any]) -> list[Any]:
        """清理较早的工具结果；任何异常都原样放行（不阻塞模型请求）。"""
        try:
            from internal.core.context_compression import (
                is_enabled,
                maybe_clear_old_tool_results,
            )
            from internal.core.context_compression.config import (
                get_microcompact_keep_recent_groups,
                get_microcompact_min_token_savings,
            )

            if not is_enabled():
                return messages
            result = maybe_clear_old_tool_results(
                messages,
                keep_recent_groups=get_microcompact_keep_recent_groups(),
                min_token_savings=get_microcompact_min_token_savings(),
            )
            if result.applied:
                logger.debug(
                    "microcompact 清理旧工具结果: cleared=%s saved=%s",
                    result.cleared_count,
                    result.tokens_saved,
                )
            return result.messages
        except Exception:
            logger.debug("microcompact 失败，使用原始消息", exc_info=True)
            return messages

    async def _wait_if_paused(self, state: AgentState) -> None:
        """任务坞挂起：在 LLM 节点边界等待恢复。

        协作式暂停：正在执行的 LLM/工具调用不会被强杀，等到本节点边界才生效；
        等待期间响应取消令牌，用户点停止可立即退出。
        """
        from internal.service.running_task_service import is_scope_paused

        task_id = str(state.get("task_id") or "")
        if not task_id or not is_scope_paused(task_id):
            return
        cancel_token = getattr(self.agent_config, "cancel_token", None)
        while is_scope_paused(task_id):
            if cancel_token is not None and cancel_token.is_cancelled():
                return
            await asyncio.sleep(0.5)

    async def _llm_node(self, state: AgentState) -> AgentState:
        """大语言模型节点（async：LLM 流式调用使用 astream，不阻塞事件循环）"""
        # 1.检测当前Agent迭代次数是否符合需求
        if state["iteration_count"] > self.agent_config.max_iteration_count:
            max_iteration_response = get_max_iteration_response()
            self.agent_queue_manager.publish(
                state["task_id"],
                AgentThought(
                    id=uuid.uuid4(),
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_MESSAGE.value,
                    thought=max_iteration_response,
                    message=messages_to_dict(state["messages"]),
                    answer=max_iteration_response,
                    latency=0,
                ))
            self.agent_queue_manager.publish(
                state["task_id"],
                AgentThought(
                    id=uuid.uuid4(),
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_END.value,
                ))
            return {
                "messages": [AIMessage(max_iteration_response)],
                "pending_skill_prompts": [],
                "narration_cue": "",
            }

        # 2.从智能体配置中提取大语言模型
        # 任务坞挂起：在 LLM 节点边界等待恢复（协作式暂停，不丢上下文、不重放步骤）。
        await self._wait_if_paused(state)
        id = uuid.uuid4()
        start_at = time.perf_counter()
        llm = self.llm
        pending_skill_prompts = self._deduplicate_pending_skill_prompts(state.get("pending_skill_prompts") or [])
        llm_messages = self._inject_pending_skill_prompts(state["messages"], pending_skill_prompts)
        # 历史图片裁剪：checkpoint 会把历史轮次的图片块带进本轮，图片数随轮次累积
        # 直到触发上游硬限制（实测 400 Too many images），故按「保留最近」统一裁剪
        llm_messages = prune_message_images(llm_messages)
        # microcompact：先清理较早的工具结果（保留最近 N 组），再做字符安全阀。
        # 只改本次请求投影，不改 state / 持久化 transcript。
        llm_messages = self._microcompact_tool_results(llm_messages)
        # 单次 prompt 字符安全阀：单轮工具循环异常膨胀时兜底（正常轮次不会触发）
        llm_messages, prompt_trimmed = self._bound_prompt_messages(
            llm_messages, max_tokens=self._prompt_token_budget(self.llm)
        )
        if prompt_trimmed:
            logger.warning(
                "prompt 超过字符安全阀，已裁剪为最近消息：保留 %s 条（原始 state %s 条）",
                len(llm_messages),
                len(state.get("messages") or []),
            )
        # 缓存前缀指纹：只反映「system + tools」是否稳定，用于报表判断缓存回归。
        # 放在所有消息变换（技能注入/图片裁剪/microcompact/预算裁剪）之后，
        # 确保度量的是实际发给 provider 的前缀。
        prefix_fingerprint = build_prefix_fingerprint(
            llm_messages, self.agent_config.tools
        )
        try:
            from internal.core.agent.adapters.hermes.midturn_redirect import (
                consume_request_redirect,
            )

            redirect_message = consume_request_redirect(str(state["task_id"]))
            if redirect_message:
                llm_messages = list(llm_messages) + [
                    HumanMessage(content=redirect_message)
                ]
                self.agent_queue_manager.publish(
                    state["task_id"],
                    AgentThought(
                        id=uuid.uuid4(),
                        task_id=state["task_id"],
                        event=QueueEvent.AGENT_ACTION.value,
                        observation=f"已收到执行中纠正，将按新指令重新规划：{redirect_message}",
                        latency=0,
                    ),
                )
        except Exception:
            logger.exception("注入 mid-turn redirect 失败")

        # 3.检测大语言模型实例是否有bind_tools方法，如果没有则不绑定，如果有还需要检测tools是否为空，不为空则绑定
        if (
            ModelFeature.TOOL_CALL.value in (getattr(llm, "features", None) or [])
            and hasattr(llm, "bind_tools")
            and callable(getattr(llm, "bind_tools"))
            and len(self.agent_config.tools) > 0
        ):
            llm = llm.bind_tools(self.agent_config.tools)

        # 4.流式调用LLM输出对应内容
        # 运行时停止令牌：用户点「停止」后由上层取消。逐 chunk 检查，
        # 命中即结束本轮生成（含工具轮），已推送的增量正文保留。
        cancel_token = getattr(self.agent_config, "cancel_token", None)
        if cancel_token is not None and cancel_token.is_cancelled():
            logger.warning(
                "LLM 节点调用前已收到停止请求，跳过本轮生成: task_id=%s",
                state["task_id"],
            )
            self._publish_plan_stopped(state)
            return {
                "messages": [AIMessage(content="")],
                "iteration_count": state["iteration_count"] + 1,
                "pending_skill_prompts": [],
                "narration_cue": "",
            }
        gathered = None
        buffered_text_chunks: list[str] = []
        saw_tool_calls = False
        cancelled = False
        # 伪工具调用剥离：当模型未真正绑定工具、却按 prompt 编造 XML 工具调用时，
        # 避免其泄漏到用户可见文本。流式跨 chunk 由状态机做前缀回撤缓冲处理。
        from internal.core.agent.entities.agent_text_sanitizer import (
            PseudoToolCallStreamFilter,
        )
        tool_names = [getattr(tool, "name", "") for tool in self.agent_config.tools]
        stream_filter = PseudoToolCallStreamFilter(tool_names)
        # 用户面「思考」叙述：按「任务 + 迭代」唯一——同一迭代内 partial→success
        # 原地更新，跨迭代各占一条（「干一段→汇报一句→再干一段」的历史不能被覆盖）。
        # running 帧标 partial（只走 SSE，不落库）；有工具调用的轮次结束后写入
        # 模型前言/推理摘要，形成「思考 → 执行」的口语节奏。
        thought_event_id = resolve_thought_event_id(
            state["task_id"], iteration=int(state.get("iteration_count") or 0)
        )
        reasoning_parts: list[str] = []
        self.agent_queue_manager.publish(
            state["task_id"],
            build_thought_progress_thought(
                task_id=state["task_id"],
                event_id=thought_event_id,
                status=ProgressStatus.RUNNING,
                text="",
                partial=True,
            ),
        )
        # 模型故障转移观测上下文：让 LLM 代理在 401/Key 失效切换模型时，
        # 能把「哪个账号/消息、原模型、实际生效模型、每一跳错误」写进 routing_log。
        from internal.service.model_failover_context import (
            get_model_failover_context,
            inherited_billing_attrs,
            reset_model_failover_context,
            set_model_failover_context,
        )

        _prev_ctx = get_model_failover_context()
        failover_token = set_model_failover_context(
            account_id=(
                self.agent_config.user_id
                or (getattr(_prev_ctx, "account_id", None) if _prev_ctx is not None else None)
            ),
            message_id=(
                self.agent_config.message_id
                or (getattr(_prev_ctx, "message_id", None) if _prev_ctx is not None else None)
            ),
            conversation_id=(
                self.agent_config.conversation_id
                or (getattr(_prev_ctx, "conversation_id", None) if _prev_ctx is not None else None)
            ),
            # AgentConfig.invoke_from 是 InvokeFrom 枚举（pydantic 会强制转回枚举），
            # 这里直接取 .value，禁止 str(enum) 写出 "InvokeFrom.XXX" 脏值。
            invoke_from=getattr(self.agent_config.invoke_from, "value", self.agent_config.invoke_from) or "",
            entrypoint="agent_llm",
            **inherited_billing_attrs(),
        )
        # 模型重试可见化：网关退避前回调这里，推一行「连接波动，正在自动重试」。
        # 使用独立 event_id，避免覆盖本轮思考卡；恢复后原地收口为 success。
        retry_event_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"model-retry:{state['task_id']}"
        )
        retry_state = {"count": 0, "closed": False}

        def _publish_retry(info: dict[str, Any]) -> None:
            attempt = int(info.get("attempt") or 0)
            max_attempts = int(info.get("max_attempts") or 0)
            delay_s = max(0.0, float(info.get("delay_ms") or 0) / 1000)
            retry_state["count"] = attempt
            retry_state["closed"] = False
            self.agent_queue_manager.publish(
                state["task_id"],
                build_thought_progress_thought(
                    task_id=state["task_id"],
                    event_id=retry_event_id,
                    status=ProgressStatus.RUNNING,
                    text=(
                        f"连接有些波动，正在自动重试（第 {attempt}/{max_attempts} 次，"
                        f"约 {delay_s:.1f} 秒后继续）"
                    ),
                    source="model_retry",
                ),
            )

        retry_token = set_retry_notifier(_publish_retry)
        try:
            async for chunk in iterate_cancelable(
                self._stream_llm_with_context_recovery(
                    llm, llm_messages, state=state
                ),
                cancel_token,
            ):
                if chunk is None:  # 跳过无效 chunk
                    continue
                if retry_state["count"] and not retry_state["closed"]:
                    retry_state["closed"] = True
                    self.agent_queue_manager.publish(
                        state["task_id"],
                        build_thought_progress_thought(
                            task_id=state["task_id"],
                            event_id=retry_event_id,
                            status=ProgressStatus.SUCCESS,
                            text="连接已恢复，继续执行",
                            source="model_retry",
                        ),
                    )
                if gathered is None:
                    gathered = chunk
                else:
                    gathered += chunk
                    if gathered is None:  # 防止部分chunk合并实现返回None
                        gathered = chunk

                if getattr(chunk, "tool_calls", None):
                    saw_tool_calls = True

                # 推理摘要（DeepSeek 等供应商的 reasoning_content）：只用于生成
                # 一句口语化「我想了一下…」，不进入最终答案正文。
                additional_kwargs = getattr(chunk, "additional_kwargs", None)
                if isinstance(additional_kwargs, dict):
                    reasoning_content = additional_kwargs.get("reasoning_content")
                    if reasoning_content:
                        reasoning_parts.append(str(reasoning_content))
                try:
                    direct_reasoning = getattr(chunk, "reasoning_content", None)
                except Exception:
                    direct_reasoning = None
                if direct_reasoning:
                    reasoning_parts.append(str(direct_reasoning))

                content = self._normalize_chunk_content(getattr(chunk, "content", ""))
                if content:
                    safe_content = stream_filter.feed(content)
                    if safe_content:
                        reviewed = self._apply_output_review(safe_content)
                        buffered_text_chunks.append(reviewed)
                        # 实时推送流式 token，让前端能看到 LLM 正在逐字输出
                        # 前端 chat-stream.ts 的 agentMessage 处理是 message.answer += answerChunk。
                        # thought 置空：本事件只是回复增量，避免与 answer 重复渲染成两张卡片。
                        self.agent_queue_manager.publish(state["task_id"], AgentThought(
                            id=id,
                            task_id=state["task_id"],
                            event=QueueEvent.AGENT_MESSAGE.value,
                            thought="",
                            message=messages_to_dict(state["messages"]),
                            answer=reviewed,
                            latency=0,
                        ))
        except Exception as e:
            logging.exception(f"LLM节点发生错误, 错误信息: {str(e)}")
            self.agent_queue_manager.publish_failure(
                state["task_id"],
                e,
                context="LLM节点发生错误",
            )
            raise
        finally:
            reset_retry_notifier(retry_token)
            reset_model_failover_context(failover_token)

        # 流是否因「用户停止」而提前结束：CancelledError 已被可取消迭代器消化，
        # 上游 Task 已关闭，这里只需看令牌状态。
        cancelled = cancelled or (
            cancel_token is not None and cancel_token.is_cancelled()
        )

        if cancelled:
            # 用户已点击「停止」：立即结束本节点，不再冲刷尾部/发布收尾卡，
            # 也不进入工具轮；已通过 AGENT_MESSAGE 推送的增量正文保留
            # （与 direct_answer 的停止语义一致）。
            logger.warning(
                "LLM 节点已按停止请求中断: task_id=%s 已推送片段=%d",
                state["task_id"],
                len(buffered_text_chunks),
            )
            self._publish_plan_stopped(state)
            return {
                "messages": [AIMessage(content="")],
                "iteration_count": state["iteration_count"] + 1,
                "pending_skill_prompts": [],
                "narration_cue": "",
            }

        # 流结束：冲刷伪工具调用剥离缓冲的尾部
        tail = stream_filter.flush()
        if tail:
            reviewed_tail = self._apply_output_review(tail)
            buffered_text_chunks.append(reviewed_tail)
            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                id=id,
                task_id=state["task_id"],
                event=QueueEvent.AGENT_MESSAGE.value,
                thought="",
                message=messages_to_dict(state["messages"]),
                answer=reviewed_tail,
                latency=0,
            ))

        if gathered is None:
            if pending_skill_prompts:
                logger.warning(
                    "技能 prompt 租约已回收: lease_ids=%s",
                    [
                        str(item.get("lease_id") or item.get("skill_id") or item.get("source_key") or "")
                        for item in pending_skill_prompts
                        if isinstance(item, dict)
                    ],
                )
            return {
                "messages": [AIMessage(content="")],
                "iteration_count": state["iteration_count"] + 1,
                "pending_skill_prompts": [],
                "narration_cue": "",
            }

        # 本轮若会进入工具执行，先把「思考/汇报」收口成一句口语（模型前言优先），
        # 让用户看到「我想了一下 → 我去执行」的节奏；最终回答轮不重复这条。
        has_tool_calls = bool(saw_tool_calls or (getattr(gathered, "tool_calls", []) or []))
        narration_cue = build_narration_cue(reasoning_parts, buffered_text_chunks) if has_tool_calls else ""
        # 模型没给前言/推理时，用首个工具的中文名生成 0 调用的模板句：
        # 前端说「我先用天气查询处理一下」，避免只有一句干巴巴的「我已经想清楚了」。
        first_tool_label = ""
        if has_tool_calls and not narration_cue:
            for call in getattr(gathered, "tool_calls", []) or []:
                tool_name = str(call.get("name") or "").strip()
                if not tool_name:
                    continue
                label = resolve_tool_label(tool_name)
                if label and label != "工具":
                    first_tool_label = label
                break
        # 无论本轮是继续调工具还是直接回答，都把「思考」收口为 success：
        # 否则最终答案已经出现，界面上还挂着「我先理一下你的需求…」在转，
        # 用户会误以为小钰还在想。工具轮的口语线索优先用模型前言。
        self.agent_queue_manager.publish(
            state["task_id"],
            build_thought_progress_thought(
                task_id=state["task_id"],
                event_id=thought_event_id,
                status=ProgressStatus.SUCCESS,
                text=narration_cue,
                tool_label=first_tool_label,
            ),
        )

        # 8.计算LLM的输入+输出的token总数
        (
            input_token_count,
            output_token_count,
            cached_token_count,
            total_token_count,
            total_price,
            unit,
            input_price,
            output_price,
        ) = self._calculate_usage(state, gathered, messages=llm_messages)

        # 11.如果类型为推理则添加智能体推理事件
        final_tool_calls = getattr(gathered, "tool_calls", []) or []
        # 某些流式实现会先在中间 chunk 暴露 tool_calls，再在最终聚合对象里补齐。
        if saw_tool_calls or final_tool_calls:
            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                id=id,
                task_id=state["task_id"],
                event=QueueEvent.AGENT_THOUGHT.value,
                thought=json.dumps(final_tool_calls, ensure_ascii=False, default=str),
                # 消息相关字段
                message=messages_to_dict(state["messages"]),
                message_token_count=input_token_count,  # 消息花费的token数
                cached_token_count=cached_token_count,  # 命中缓存的token数（缓存价计费）
                prefix_fingerprint=prefix_fingerprint,  # 同会话相邻轮次不变=前缀稳定
                message_unit_price=input_price,  # 单价
                message_price_unit=unit,  # 价格单位
                # 答案相关字段
                answer="",
                answer_token_count=output_token_count,
                answer_unit_price=output_price,
                answer_price_unit=unit,
                # Agent推理相关字段
                total_token_count=total_token_count,
                total_price=total_price,
                latency=(time.perf_counter() - start_at),
            ))
            return {
                "messages": [gathered],
                "iteration_count": state["iteration_count"] + 1,
                "pending_skill_prompts": [],
                # 供 _tools_node 生成「我在帮你…」的口语线索（不影响模型上下文）
                "narration_cue": narration_cue,
            }

        final_content = self._finalize_llm_output(state, "".join(buffered_text_chunks))
        final_content = self._postprocess_llm_output(state, final_content)

        # 任务拆解卡收尾：与深度路径「待办事项最终快照」同一语义（error/cancelled
        # 保留、其余→已完成）。只有**本轮真的更新过 todo** 才收口：checkpoint 会带上
        # 上一轮的 todo_steps，无条件收口会在新问题里重发一张无关的旧计划卡。
        final_plan = None
        if state.get("todo_steps_updated"):
            final_plan = build_plan_final_snapshot(
                task_id=state["task_id"],
                todos=state.get("todo_steps") or [],
            )
        if final_plan is not None:
            self.agent_queue_manager.publish(state["task_id"], final_plan)

        if buffered_text_chunks:
            # 流式 chunk 已通过上面的循环实时推送，这里只发一条空 answer 的 AGENT_MESSAGE
            # 用于 token 统计和触发 AGENT_END（避免前端重复累加完整 answer）
            if pending_skill_prompts:
                logger.warning(
                    "技能 prompt 租约已回收: lease_ids=%s",
                    [
                        str(item.get("lease_id") or item.get("skill_id") or item.get("source_key") or "")
                        for item in pending_skill_prompts
                        if isinstance(item, dict)
                    ],
                )
            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                id=id,
                task_id=state["task_id"],
                event=QueueEvent.AGENT_MESSAGE.value,
                thought="",
                # 消息相关字段
                message=messages_to_dict(state["messages"]),
                message_token_count=input_token_count,  # 消息花费的token数
                cached_token_count=cached_token_count,  # 命中缓存的token数（缓存价计费）
                prefix_fingerprint=prefix_fingerprint,  # 同会话相邻轮次不变=前缀稳定
                message_unit_price=input_price,  # 单价
                message_price_unit=unit,  # 价格单位
                # 答案相关字段
                answer="",
                answer_token_count=output_token_count,
                answer_unit_price=output_price,
                answer_price_unit=unit,
                # Agent推理相关字段
                total_token_count=total_token_count,
                total_price=total_price,
                latency=(time.perf_counter() - start_at),
            ))
            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                id=uuid.uuid4(),
                task_id=state["task_id"],
                event=QueueEvent.AGENT_END.value,
            ))
        else:
            # 无流式 chunk（例如 LLM 返回空内容或仅 tool_calls 已处理），发完整 answer 兜底
            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                id=id,
                task_id=state["task_id"],
                event=QueueEvent.AGENT_MESSAGE.value,
                thought="",
                message=messages_to_dict(state["messages"]),
                answer=final_content,
                prefix_fingerprint=prefix_fingerprint,
                latency=(time.perf_counter() - start_at),
            ))

        return {
            "messages": [AIMessage(content=final_content)],
            "iteration_count": state["iteration_count"] + 1,
            "pending_skill_prompts": [],
            "narration_cue": "",
        }

    def _finalize_llm_output(self, state: AgentState, content: str) -> str:
        """把最终输出收口成用户可见文本。"""
        from internal.core.agent.entities.agent_text_sanitizer import (
            strip_pseudo_tool_call_markup,
        )
        tool_names = [getattr(tool, "name", "") for tool in self.agent_config.tools]
        stripped = strip_pseudo_tool_call_markup(content, tool_names)
        return self._sanitize_sandbox_artifact_text(self._apply_output_review(stripped))

    def _postprocess_llm_output(self, state: AgentState, content: str) -> str:
        """给最终输出留一个可覆写的后处理钩子。"""
        return content

    def _publish_tool_progress(
        self,
        state: AgentState,
        event_id,
        tool_call: dict,
        *,
        status: str,
        tool: Any = None,
        reason: str = "",
        duration_ms: int = 0,
        user_action: dict | None = None,
        workbench: dict | None = None,
        disk_card: dict | None = None,
        display: dict | None = None,
        parallel_group: str = "",
        parallel_index: int = 0,
        parallel_total: int = 0,
    ) -> None:
        """发布用户面工具步骤进度（与 agent_action 同 event_id，原地更新 running→success/error）。

        `user_action`：工具结果里声明的「需要用户当场做的动作」透传到进度载荷，
        前端渲染成对话内可点击卡片（如平台登录扫码）。
        `workbench`：工具结果里声明的「可视化作业面」（如出片草稿）透传到进度载荷，
        前端据此打开右侧工作台对应作业面。
        `disk_card`：工具结果里声明的「磁盘作业面板」（清理 / 软件搬家 / 磁盘整理）透传到
        进度载荷，前端渲染成带现状数据与可选动作的卡片。
        `display`：命令/目录/退出码/输出预览等可视化字段（user_progress 统一构造）。
        """
        # 后台任务查询/停止（task_id）：后台卡本身已由 watcher 原地更新，
        # 每次轮询再生成一张「命令已完成」的空卡只会刷屏——用户面不发布，
        # 技术面 agent_action 仍保留查询记录。
        if str(tool_call.get("name") or "") == "os_terminal":
            args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
            if str(args.get("task_id") or "").strip():
                return
        self.agent_queue_manager.publish(
            state["task_id"],
            build_tool_progress_thought(
                task_id=state["task_id"],
                event_id=event_id,
                tool_name=str(tool_call.get("name") or ""),
                tool=tool,
                status=status,
                reason=reason,
                duration_ms=duration_ms,
                user_action=user_action,
                workbench=workbench,
                disk_card=disk_card,
                display=display,
                parallel_group=parallel_group,
                parallel_index=parallel_index,
                parallel_total=parallel_total,
            ),
        )

    def _build_tool_output_emitter(
        self,
        state: AgentState,
        event_id,
        tool_call: dict,
        *,
        batch_group: str,
        parallel_index: int,
        parallel_total: int,
    ):
        """构造终端增量输出的 emitter（注入给工具，见 tool_output_stream）。

        只对 ``os_terminal`` 生效：worker 的 /exec_stream 帧经 emitter 合并为
        **有界预览**（末尾 20 行 / 2000 字符）后作为 partial 进度发布——
        同一 event_id 原地更新、ephemeral（不落 Redis）、终态事件仍带完整结果。
        """
        tool_name = str(tool_call.get("name") or "")
        if tool_name != "os_terminal":
            return None
        base_display = build_tool_call_display_payload(tool_name, tool_call.get("args"))
        buffer: list[str] = []
        line_count = 0
        last_emit_at = 0.0

        def emit(frame: dict) -> None:
            nonlocal line_count, last_emit_at
            kind = str(frame.get("type") or "")
            if kind not in {"stdout", "stderr"}:
                return
            text = str(frame.get("data") or "")
            if not text:
                return
            buffer.append(text)
            line_count += text.count("\n") + (0 if text.endswith("\n") else 1)
            # 缓冲有界：只保留末尾 8000 字符，长命令不会把内存/预览撑爆
            combined = "".join(buffer)
            if len(combined) > 8000:
                buffer[:] = [combined[-8000:]]
            now = time.monotonic()
            if now - last_emit_at < self._TOOL_OUTPUT_THROTTLE_SECONDS:
                return
            last_emit_at = now
            preview = "\n".join(combined.splitlines()[-20:])
            if len(preview) > 2000:
                preview = preview[-2000:]
            display = {
                **base_display,
                "output_preview": preview,
                "output_lines": line_count,
                "output_truncated": line_count > 20 or len(combined) > 2000,
            }
            self.agent_queue_manager.publish(
                state["task_id"],
                build_tool_progress_thought(
                    task_id=state["task_id"],
                    event_id=event_id,
                    tool_name=tool_name,
                    tool=None,
                    status=ProgressStatus.RUNNING,
                    display=display,
                    parallel_group=batch_group,
                    parallel_index=parallel_index,
                    parallel_total=parallel_total,
                    partial=True,
                ),
                ephemeral=True,
            )

        return emit

    def _build_tool_background_registrar(
        self,
        state: AgentState,
        event_id,
        tool_call: dict,
        *,
        batch_group: str,
        parallel_index: int,
        parallel_total: int,
    ):
        """构造后台任务注册器：工具启动后台命令后，watcher 轮询 /exec_status 回投进度。

        阶段 3a 边界：watcher 在本轮存活期间把增量输出与终态写回 SSE；本轮已结束时
        事件无人消费，任务结果仍保留在 worker 注册表（30 分钟），Agent 可用
        ``os_terminal(task_id=...)`` 查询。

        **能力判定而非工具名白名单**：任何工具只要启动后台任务并调用
        ``registrar(task_id, payload)`` 就会被观察（视频拆解、批量渲染等长任务
        无需再改 agent 代码）。轮询按已运行时长指数退避（1.5s→15s），避免长任务
        把设备与服务端打成轮询热点。用户停止本轮时 watcher 会 kill 设备任务
        （可中断），并推「已停止」终态。
        """
        tool_name = str(tool_call.get("name") or "")
        base_display = build_tool_call_display_payload(tool_name, tool_call.get("args"))
        cancel_token = getattr(self.agent_config, "cancel_token", None)
        # 默认观察窗口按后台任务硬天花板（4h）+ 宽限；工具可用 payload.watch_seconds 覆盖
        default_watch_seconds = 4 * 3600 + 600

        def register(task_id: str, payload: dict) -> None:
            try:
                max_watch_seconds = int(payload.get("watch_seconds") or 0)
            except (TypeError, ValueError):
                max_watch_seconds = 0
            max_watch_seconds = max_watch_seconds or default_watch_seconds

            def _watch() -> None:
                from internal.core.tools.builtin_tools.providers.host_background_job import (
                    background_job_result,
                    kill_background_job,
                )
                from internal.core.tools.builtin_tools.providers.worker_client import (
                    call_host_worker,
                )

                deadline = time.monotonic() + max_watch_seconds
                started_at = time.monotonic()
                last_preview: str | None = None
                while time.monotonic() < deadline:
                    # 1.5s 起，按已运行分钟数指数退避，封顶 15s：短任务仍近实时，
                    # 长任务（视频拆解/渲染）不会产生 2400 次/小时的无效查询
                    elapsed = time.monotonic() - started_at
                    time.sleep(min(1.5 * (2 ** int(elapsed // 60)), 15.0))
                    # 用户停止本轮 → 杀掉设备上的后台任务（杀进程树），推「已停止」
                    if cancel_token is not None and cancel_token.is_cancelled():
                        stop_result = kill_background_job(task_id, payload=payload)
                        stop_thought = build_tool_progress_thought(
                            task_id=state["task_id"],
                            event_id=event_id,
                            tool_name=tool_name,
                            tool=None,
                            status=ProgressStatus.ERROR,
                            reason="cancelled",
                            display={
                                **base_display,
                                "background": True,
                                "task_id": task_id,
                                "summary": (
                                    "已按用户请求停止后台任务"
                                    if isinstance(stop_result, dict)
                                    and (stop_result.get("ok") or stop_result.get("cancelled"))
                                    else "本轮已停止；后台任务停止指令未确认，可稍后按 task_id 查询"
                                ),
                            },
                            parallel_group=batch_group,
                            parallel_index=parallel_index,
                            parallel_total=parallel_total,
                        )
                        self.agent_queue_manager.publish(state["task_id"], stop_thought)
                        self._persist_background_completion(stop_thought)
                        return
                    status = call_host_worker(
                        {
                            "task_id": task_id,
                            "requester": payload.get("requester"),
                            "device_id": payload.get("device_id"),
                        },
                        purpose="/exec_status",
                        error_prefix="查询后台任务失败",
                        timeout=30,
                    )
                    if not isinstance(status, dict) or not status.get("ok"):
                        final_thought = build_tool_progress_thought(
                            task_id=state["task_id"],
                            event_id=event_id,
                            tool_name=tool_name,
                            tool=None,
                            status=ProgressStatus.ERROR,
                            reason="error",
                            display={
                                **base_display,
                                "background": True,
                                "task_id": task_id,
                                "summary": str(
                                    (status or {}).get("error")
                                    or "后台任务不可查询（可能已过期）"
                                ),
                            },
                            parallel_group=batch_group,
                            parallel_index=parallel_index,
                            parallel_total=parallel_total,
                        )
                        self.agent_queue_manager.publish(state["task_id"], final_thought)
                        self._persist_background_completion(final_thought)
                        return
                    task_status = str(status.get("status") or "running")
                    preview = str(status.get("output_preview") or "")
                    display = {
                        **base_display,
                        "background": True,
                        "task_id": task_id,
                        "output_preview": preview,
                        "output_lines": int(status.get("output_lines") or 0),
                        "output_truncated": bool(status.get("output_truncated")),
                        # 超过软预算只提示（不杀任务）：前端据此显示「已超预期，可停止」
                        "over_budget": bool(status.get("over_budget")),
                    }
                    if task_status == "running":
                        if preview != last_preview:
                            last_preview = preview
                            self.agent_queue_manager.publish(
                                state["task_id"],
                                build_tool_progress_thought(
                                    task_id=state["task_id"],
                                    event_id=event_id,
                                    tool_name=tool_name,
                                    tool=None,
                                    status=ProgressStatus.RUNNING,
                                    display=display,
                                    parallel_group=batch_group,
                                    parallel_index=parallel_index,
                                    parallel_total=parallel_total,
                                    partial=True,
                                ),
                                ephemeral=True,
                            )
                        continue
                    # 终态：优先用 worker 返回的完整结果构造摘要/输出预览（与前台一致）
                    # 终态结果的归一只在 host_background_job 一处：worker 带 result 就用它，
                    # 缺失时用状态字段兜底（与前台结果结构一致）
                    result_text = json.dumps(
                        background_job_result(status), ensure_ascii=False, default=str
                    )
                    final_display = build_tool_display_payload(
                        tool_name,
                        result_text,
                        tool_args=tool_call.get("args"),
                        duration_ms=int(status.get("duration_ms") or 0),
                    )
                    final_display.update(
                        {
                            "background": True,
                            "task_id": task_id,
                            # 后台任务统一用终端卡渲染（输出预览 + 任务 ID + 继续/停止），
                            # 否则非 os_terminal 的长任务终态会退化成无输出的通用卡
                            "tool_kind": "terminal",
                        }
                    )
                    final_thought = build_tool_progress_thought(
                        task_id=state["task_id"],
                        event_id=event_id,
                        tool_name=tool_name,
                        tool=None,
                        status=(
                            ProgressStatus.SUCCESS
                            if task_status == "success"
                            else ProgressStatus.ERROR
                        ),
                        reason="" if task_status == "success" else "error",
                        duration_ms=int(status.get("duration_ms") or 0),
                        display=final_display,
                        parallel_group=batch_group,
                        parallel_index=parallel_index,
                        parallel_total=parallel_total,
                    )
                    self.agent_queue_manager.publish(state["task_id"], final_thought)
                    self._persist_background_completion(final_thought)
                    return

            threading.Thread(
                target=_watch, daemon=True, name=f"bg-watch-{task_id[:8]}"
            ).start()

        return register

    def _publish_plan_stopped(self, state: AgentState) -> None:
        """用户停止 → 任务拆解卡收口（未完成条目标记为「已取消」）。

        历史缺陷（2026-11-23 用户截图）：点终止后主会话已停，但任务清单卡仍显示
        「等待中」，看起来像工具还在跑。停止路径此前只停执行、不发布收口快照。
        与正常收尾共用同一 event_id（原地更新同一张卡）。
        """
        try:
            snapshot = build_plan_stopped_snapshot(
                task_id=state["task_id"],
                todos=state.get("todo_steps") or [],
            )
        except Exception:  # noqa: BLE001 - 收口失败不得影响停止本身
            logger.debug("构造停止时的任务卡快照失败", exc_info=True)
            return
        if snapshot is None:
            return
        try:
            self.agent_queue_manager.publish(state["task_id"], snapshot)
        except Exception:  # noqa: BLE001
            logger.debug("发布停止时的任务卡快照失败", exc_info=True)

    def _persist_background_completion(self, thought: AgentThought) -> None:
        """本轮已结束时，把后台任务终态进度补写到消息（刷新会话仍能看到结果）。

        后台 watcher 在本轮结束后发布的事件没有 SSE 消费者；这里直接补一条
        ``MessageAgentThought``。本轮仍活跃时执行器也会落库同一 event_id——按
        event_id + 终态去重；极端竞态下最多多一行，前端按 event_id 合并为同一张卡。
        """
        message_id = getattr(self.agent_config, "message_id", None)
        if not message_id:
            return
        progress = (
            thought.tool_input.get(PROGRESS_FIELD)
            if isinstance(thought.tool_input, dict)
            else None
        )
        if not isinstance(progress, dict):
            return
        if str(progress.get("status") or "") not in {"success", "error"}:
            return
        event_id = str(progress.get("event_id") or "")
        if not event_id:
            return

        from sqlalchemy import func

        from internal.extension.database_extension import db
        from internal.lib.runtime_context import app_session_scope
        from internal.model import Message, MessageAgentThought

        try:
            with app_session_scope(), db.sync_auto_commit() as session:
                message = session.query(Message).filter(Message.id == message_id).first()
                if message is None:
                    return
                existing = (
                    session.query(MessageAgentThought.id)
                    .filter(
                        MessageAgentThought.message_id == message.id,
                        MessageAgentThought.event == QueueEvent.AGENT_PROGRESS.value,
                        MessageAgentThought.tool_input["progress"]["event_id"].astext == event_id,
                        MessageAgentThought.tool_input["progress"]["status"].astext.in_(
                            ["success", "error"]
                        ),
                    )
                    .first()
                )
                if existing is not None:
                    return
                max_position = (
                    session.query(func.max(MessageAgentThought.position))
                    .filter(MessageAgentThought.message_id == message.id)
                    .scalar()
                )
                session.add(
                    MessageAgentThought(
                        app_id=message.app_id,
                        conversation_id=message.conversation_id,
                        message_id=message.id,
                        invoke_from=message.invoke_from,
                        created_by=message.created_by,
                        position=int(max_position or 0) + 1,
                        event=thought.event,
                        thought=thought.thought or "",
                        observation=thought.observation or "",
                        tool=thought.tool or "",
                        tool_input=thought.tool_input or {},
                        message=thought.message or [],
                        latency=float(thought.latency or 0),
                    )
                )
        except Exception:  # noqa: BLE001 - 补写失败不影响任务结果查询
            logger.warning(
                "后台任务终态补写消息失败（任务结果仍可从 task_id 查询）", exc_info=True
            )

    @staticmethod
    def _extract_result_declaration(
        tool_result: Any, key: str, *, discriminator: str = "type"
    ) -> dict | None:
        """从工具结果 JSON 里取一个声明字段（``user_action`` / ``workbench`` / ``disk_card`` 通用约定）。

        约定：工具结果若含 ``{key: {<discriminator>: "...", ...}}``，视为一条「工具声明」，
        由调用方提升到进度载荷 → 前端按声明类型渲染（对话内卡片 / 右侧工作台作业面）。
        工具侧只负责声明，不塞 UI 细节。`discriminator` 默认 ``type``；
        `disk_card` 用 ``kind`` 作判别字段。
        """
        if not isinstance(tool_result, str):
            return None
        text = tool_result.strip()
        if not text.startswith("{"):
            return None
        try:
            import json as _json

            payload = _json.loads(text)
        except Exception:  # noqa: BLE001 - 非 JSON 结果没有声明
            return None
        if not isinstance(payload, dict):
            return None
        declaration = payload.get(key)
        if isinstance(declaration, dict) and str(declaration.get(discriminator) or "").strip():
            return declaration
        return None

    @classmethod
    def _extract_user_action(cls, tool_result: Any) -> dict | None:
        """从工具结果 JSON 里取 `user_action`（通用约定，不针对具体工具）。

        约定：工具结果若含 `{"user_action": {"type": "...", ...}}`，视为「需要用户做一个动作」，
        由本方法提升到进度载荷 → 前端在对话内渲染成可操作卡片。工具侧只负责声明，
        不在结果里塞 UI 细节（前端按 type 决定渲染）。
        """
        return cls._extract_result_declaration(tool_result, "user_action")

    @classmethod
    def _extract_workbench(cls, tool_result: Any) -> dict | None:
        """从工具结果 JSON 里取 `workbench`（通用约定，不针对具体工具）。

        约定：工具结果若含 `{"workbench": {"type": "video_draft", "id": "...", ...}}`，
        视为「本次产物有一个可视化作业面」→ 前端打开右侧工作台对应作业面
        （与 user_action 同一条「工具声明 → 前端渲染」机制）。
        """
        return cls._extract_result_declaration(tool_result, "workbench")

    @classmethod
    def _extract_disk_card(cls, tool_result: Any) -> dict | None:
        """从工具结果 JSON 里取 `disk_card`（磁盘作业面板声明，不针对具体工具）。

        约定：工具结果若含 `{"disk_card": {"kind": "cleanup|mover|defrag", ...}}`，
        视为「本次磁盘作业有一个可视化面板」→ 前端渲染成带现状数据与可选动作的卡片
        （分类体积 / 候选程序 / 碎片率 + 操作按钮），与 user_action 同一条机制。
        以 `kind` 作为判别字段（user_action/workbench 用 `type`）。
        """
        declaration = cls._extract_result_declaration(tool_result, "disk_card", discriminator="kind")
        return declaration

    def _plan_scheduled_rounds(
        self,
        tool_calls: list[dict],
        tools_by_name: dict,
        tools_by_alias: dict,
        tool_policy: ToolPolicy,
    ):
        """批内调度计划：返回 (rounds, hints)；None 表示整批回退串行主循环。

        回退条件（任一命中）：工具缺失、危险工具、需要确认、技能加载提示、
        以及分类器标记 serial_reason 的工具（终端/设备/媒体/子代理/状态变更）。
        """
        from internal.core.agent.tool_scheduling import (
            batch_fallback_reason,
            build_rounds,
            resolve_schedule_hint,
        )

        hints = []
        for tool_call in tool_calls:
            name = str(tool_call.get("name") or "")
            tool = self._resolve_tool(name, tools_by_name, tools_by_alias)
            if tool is None:
                return None
            if tool_policy.is_dangerous_tool(name):
                return None
            if tool_policy.is_hard_fail_tool(name):
                return None
            args = tool_call.get("args") or {}
            if tool_policy.requires_confirmation(name, args):
                return None
            if self._is_prompt_only_skill_loader_tool(name):
                return None
            hints.append(resolve_schedule_hint(tool, name, args))

        if batch_fallback_reason(hints):
            return None
        rounds = build_rounds(hints)
        # 没有真正的并行收益时走串行主循环：保留审批/状态回写等既有语义
        if all(len(bucket) <= 1 for bucket in rounds):
            return None
        return rounds, hints

    def _run_scheduled_tools(
        self,
        state: AgentState,
        tool_calls: list[dict],
        tools_by_name: dict,
        tools_by_alias: dict,
        tool_policy: ToolPolicy,
        batch_group: str,
        rounds: list[list[int]],
    ) -> AgentState:
        """按资源冲突分轮执行；ToolMessage 与终态进度按**原调用顺序**回填。

        并发边界：只把 ``tool.invoke`` 放进线程池；进度发布仍在当前线程按轮次/顺序执行，
        因此事件顺序确定、便于前端按 event_id 合并。每个任务经
        ``run_in_app_context`` 获得独立 app context 与调用方 contextvars。
        """
        from concurrent.futures import ThreadPoolExecutor

        from internal.lib.runtime_context import run_in_app_context

        batch_total = len(tool_calls)
        cancel_token = getattr(self.agent_config, "cancel_token", None)
        event_ids = [uuid.uuid4() for _ in tool_calls]
        resolved_tools = [
            self._resolve_tool(str(tc.get("name") or ""), tools_by_name, tools_by_alias)
            for tc in tool_calls
        ]

        # 1.按轮执行：每轮先上 running（同批 i/N），再并发；取消后不再启动新轮次
        #    run_in_app_context 必须每次在派发线程内新建 wrapper：contextvars 快照
        #    在包装时捕获，复用同一 Context 会并发进入报错。
        def _make_job(index: int, tool_call: dict):
            tool = resolved_tools[index]

            def _job() -> dict[str, Any]:
                started = time.perf_counter()
                try:
                    if tool is None:
                        raise LookupError(
                            self._build_tool_not_found_result(
                                str(tool_call.get("name") or ""), tools_by_name
                            )
                        )
                    if tool_policy.is_dangerous_tool(str(tool_call.get("name") or "")):
                        raise PermissionError("危险工具禁止自动调用，请联系管理员处理")
                    execution_target = getattr(
                        self.agent_config, "execution_target", None
                    )
                    target_token = (
                        set_execution_target(execution_target)
                        if execution_target is not None
                        else None
                    )
                    # 子代理宿主上下文：与 execution_target 同模式（ContextVar
                    # 不跨线程继承，必须在本线程按 agent_config 重新 set）
                    subagent_host = getattr(self.agent_config, "subagent_host", None)
                    subagent_token = (
                        set_subagent_host(subagent_host)
                        if subagent_host is not None
                        else None
                    )
                    try:
                        value = self._invoke_tool_with_retry(
                            tool,
                            tool_call,
                            cancel_token=cancel_token,
                            message_id=str(
                                getattr(self.agent_config, "message_id", "") or ""
                            ),
                        )
                    finally:
                        reset_execution_target(target_token)
                        reset_subagent_host(subagent_token)
                    return {
                        "ok": True,
                        "value": value,
                        "duration_ms": int((time.perf_counter() - started) * 1000),
                    }
                except Exception as exc:  # noqa: BLE001 - 单个失败不影响同批其它工具
                    return {
                        "ok": False,
                        "error": exc,
                        "duration_ms": int((time.perf_counter() - started) * 1000),
                    }

            return _job

        outcomes: dict[int, dict[str, Any]] = {}
        cancelled_mid_batch = False
        hard_stop = False
        hard_stop_answer = ""
        for round_indices in rounds:
            if cancel_token is not None and cancel_token.is_cancelled():
                cancelled_mid_batch = True
                break
            for index in round_indices:
                self._publish_tool_progress(
                    state,
                    event_ids[index],
                    tool_calls[index],
                    status=ProgressStatus.RUNNING,
                    tool=resolved_tools[index],
                    display=build_tool_call_display_payload(
                        str(tool_calls[index].get("name") or ""),
                        tool_calls[index].get("args"),
                    ),
                    parallel_group=batch_group,
                    parallel_index=index + 1,
                    parallel_total=batch_total,
                )
            with ThreadPoolExecutor(
                max_workers=min(4, len(round_indices)),
                thread_name_prefix="agent-parallel-tool",
            ) as pool:
                futures = {
                    pool.submit(
                        run_in_app_context(_make_job(index, tool_calls[index]))
                    ): index
                    for index in round_indices
                }
                for future, index in futures.items():
                    try:
                        outcomes[index] = future.result()
                    except Exception as exc:  # noqa: BLE001 - wrapper 自身异常
                        outcomes[index] = {
                            "ok": False,
                            "error": exc,
                            "duration_ms": 0,
                        }

            # 硬停止（依赖能力不可用）：同轮内已启动的无法回滚，但后续轮次不再执行
            for index, outcome in outcomes.items():
                if not outcome.get("ok"):
                    continue
                answer = self._extract_hard_stop_answer(outcome.get("value"))
                if answer:
                    hard_stop = True
                    hard_stop_answer = answer
                    break
            if hard_stop:
                break

        for index in range(batch_total):
            if index in outcomes:
                continue
            if cancelled_mid_batch:
                outcomes[index] = {
                    "ok": False,
                    "error": "用户已停止",
                    "duration_ms": 0,
                    "cancelled": True,
                }
            elif hard_stop:
                outcomes[index] = {
                    "ok": False,
                    "error": "依赖能力不可用，未执行",
                    "duration_ms": 0,
                    "cancelled": True,
                    "cancelled_reason": "因依赖能力不可用，本批剩余工具未执行。",
                }
            else:
                outcomes[index] = {
                    "ok": False,
                    "error": RuntimeError("调度执行结果缺失"),
                    "duration_ms": 0,
                }

        # 3.按原调用顺序组装 ToolMessage / 技术事件 / 终态进度
        messages = []
        narration_actions = list(state.get("narration_actions") or [])
        retrieval_names = {
            str(getattr(tool_policy, "dataset_retrieval_tool_name", "dataset_retrieval") or ""),
            "search_knowledge_base",
            "recall_dataset",
        }
        for index, tool_call in enumerate(tool_calls):
            outcome = outcomes.get(index) or {
                "ok": False,
                "error": RuntimeError("调度执行结果缺失"),
                "duration_ms": 0,
            }
            event_id = event_ids[index]
            tool = resolved_tools[index]
            tool_name = str(tool_call.get("name") or "")
            cancelled = bool(outcome.get("cancelled"))
            tool_failed = not outcome.get("ok")
            if cancelled:
                tool_result = str(
                    outcome.get("cancelled_reason") or "用户已停止，本工具未执行"
                )
            elif tool_failed:
                tool_result = self._append_alternative_tool_hint(
                    f"工具执行出错: {outcome.get('error')}", tool_name
                )
            else:
                tool_result = outcome.get("value")
                # 结构化失败（{"ok": false, ...}）同样按失败渲染，避免「已完成但无结果」
                if classify_tool_payload(tool_result, tool_name=tool_name) is not None:
                    tool_failed = True
            serialized = (
                tool_result
                if isinstance(tool_result, str)
                else json.dumps(tool_result, ensure_ascii=False, default=str)
            )
            # 上下文与展示统一截断：大结果（如数千条审计明细）原样入模会撑爆
            # 上下文（2026-11-20 实测 125 万 tokens → 400）。截断标记让模型改用分页参数。
            from internal.lib.tool_result_limits import clamp_tool_result

            clamped = clamp_tool_result(serialized, tool_name=tool_name)
            user_visible = self._build_user_visible_tool_result(tool_name, clamped)
            messages.append(
                ToolMessage(
                    tool_call_id=tool_call.get("id"),
                    content=clamped,
                    name=tool_name,
                )
            )
            duration_ms = int(outcome.get("duration_ms") or 0)
            event = (
                QueueEvent.DATASET_RETRIEVAL.value
                if tool_name in retrieval_names
                else QueueEvent.AGENT_ACTION.value
            )
            self.agent_queue_manager.publish(
                state["task_id"],
                AgentThought(
                    id=event_id,
                    task_id=state["task_id"],
                    event=event,
                    observation=user_visible,
                    tool=tool_name,
                    tool_input=tool_call.get("args") or {},
                    latency=duration_ms / 1000,
                ),
            )
            tool_display = build_tool_display_payload(
                tool_name,
                tool_result,
                tool_args=tool_call.get("args"),
                duration_ms=duration_ms,
            )
            self._publish_tool_progress(
                state,
                event_id,
                tool_call,
                status=(
                    ProgressStatus.CANCELLED
                    if cancelled
                    else (ProgressStatus.ERROR if tool_failed else ProgressStatus.SUCCESS)
                ),
                tool=tool,
                reason="cancelled" if cancelled else ("error" if tool_failed else ""),
                duration_ms=duration_ms,
                display=tool_display,
                user_action=self._extract_user_action(tool_result),
                workbench=self._extract_workbench(tool_result),
                disk_card=self._extract_disk_card(tool_result),
                parallel_group=batch_group,
                parallel_index=index + 1,
                parallel_total=batch_total,
            )
            if not cancelled:
                narration_actions.append(
                    {
                        "tool_label": resolve_tool_label(tool_name, tool),
                        "status": "error" if tool_failed else "success",
                        "summary": str((tool_display or {}).get("summary") or ""),
                        "tool_kind": str((tool_display or {}).get("tool_kind") or ""),
                    }
                )

        try:
            from internal.core.context_compression import compress_langchain_tool_messages

            compress_langchain_tool_messages(messages, protect_recent=0)
        except Exception:
            logger.exception("context compression skipped for parallel tool messages")

        messages = self._apply_tool_result_policy(messages, self.agent_config)

        if hard_stop and hard_stop_answer:
            self.agent_queue_manager.publish(
                state["task_id"],
                AgentThought(
                    id=uuid.uuid4(),
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_MESSAGE.value,
                    thought="",
                    message=messages_to_dict(state["messages"] + messages),
                    answer=hard_stop_answer,
                    latency=0,
                ),
            )
            self.agent_queue_manager.publish(
                state["task_id"],
                AgentThought(
                    id=uuid.uuid4(),
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_END.value,
                ),
            )

        todo_steps = list(state.get("todo_steps") or [])
        narration_revision = self._schedule_turn_narration(
            state,
            narration_actions=narration_actions,
            todo_steps=todo_steps,
            narration_revision=int(state.get("narration_revision") or 0),
        )

        return {
            "messages": messages,
            "pending_skill_prompts": self._deduplicate_pending_skill_prompts(
                state.get("pending_skill_prompts") or []
            ),
            "authorized_tools": list(state.get("authorized_tools") or []),
            "denied_tools": list(state.get("denied_tools") or []),
            "loaded_skill_prompt_keys": list(state.get("loaded_skill_prompt_keys") or []),
            "todo_steps": todo_steps,
            "narration_actions": narration_actions,
            "narration_revision": narration_revision,
            "hard_stop": hard_stop,
            "approval_suspended": False,
            # 把本轮**并行执行**的调用补记进守卫/预算计数：此前并行批次既不走
            # _evaluate_action_guard 也不写 action_counts/retrieval_counts，
            # 等于「并行触发的工具不计次」——模型只要持续并行搜索就能绕过
            # 6 次检索预算（2026-12-04 审计发现）。这里只做记账，让下一轮
            # 串行守卫能看到真实次数；本轮不追加拦截，避免改动并发语义。
            **self._carry_forward_tool_counts(state, tool_calls),
        }

    def _schedule_turn_narration(
        self,
        state: AgentState,
        *,
        narration_actions: list[dict],
        todo_steps: list[dict],
        narration_revision: int,
        blocked: bool = False,
    ) -> int:
        """本批工具结束后异步生成整轮动作摘要；返回新的 narration revision。"""
        if (
            not narration_actions
            or blocked
            or not bool(getattr(self.agent_config, "enable_long_term_memory", False))
        ):
            return narration_revision
        narration_revision += 1
        query = ""
        for history_message in reversed(state.get("messages") or []):
            if getattr(history_message, "type", "") != "human":
                continue
            content = getattr(history_message, "content", "")
            if isinstance(content, str):
                query = content.strip()
            elif isinstance(content, list):
                query = " ".join(
                    str(part.get("text") or "")
                    for part in content
                    if isinstance(part, dict)
                ).strip()
            if query:
                break
        plan_steps = [
            str(item.get("content") or item.get("title") or "").strip()
            for item in todo_steps
            if isinstance(item, dict)
        ]
        plan_steps = [item for item in plan_steps if item]
        try:
            from internal.core.agent.turn_narration_summarizer import (
                schedule_turn_summary,
            )

            # 异步摘要只补全「本轮迭代」的叙述：用同一 iteration 的 event_id，
            # 否则会用更高 revision 覆盖掉历史轮次（旧实现的跨轮丢汇报根因）。
            summary_event_id = resolve_thought_event_id(
                state["task_id"], iteration=int(state.get("iteration_count") or 0)
            )

            def _publish_summary(_task_id: str, text: str, revision: int) -> None:
                self.agent_queue_manager.publish(
                    state["task_id"],
                    build_thought_progress_thought(
                        task_id=state["task_id"],
                        event_id=summary_event_id,
                        status=ProgressStatus.SUCCESS,
                        text=text,
                        revision=revision,
                        source="async_summary",
                    ),
                )

            from internal.core.agent.conversation_profiles import (
                entry_kind_for_invoke_from,
            )

            invoke_from_value = getattr(
                self.agent_config.invoke_from,
                "value",
                self.agent_config.invoke_from,
            ) or ""
            entry_kind = entry_kind_for_invoke_from(str(invoke_from_value))
            schedule_turn_summary(
                task_id=state["task_id"],
                event_id=summary_event_id,
                query=query,
                plan_steps=plan_steps,
                actions=narration_actions,
                revision=narration_revision,
                entry_kind=entry_kind,
                publisher=_publish_summary,
            )
        except Exception:
            logger.warning("提交异步思考摘要失败（不影响主流程）", exc_info=True)

        return narration_revision

    def _tools_node(self, state: AgentState) -> AgentState:
        """工具执行节点"""
        # 1.将工具列表转换成字典，便于调用指定的工具
        tool_policy = getattr(self.agent_config, "tool_policy", None) or ToolPolicy()
        # 视觉闭环预算：每轮最多把 2 张工具截图提升为图片块（防 token 膨胀）
        tool_image_budget = {"remaining": MAX_TOOL_IMAGES_PER_TURN}
        tools_by_name = {tool.name: tool for tool in self.agent_config.tools}
        tools_by_alias = {}
        for tool in self.agent_config.tools:
            alias = self._normalize_tool_alias(tool.name)
            if alias and alias not in tools_by_alias:
                tools_by_alias[alias] = tool

        # 2.提取消息中的工具调用参数
        tool_calls = state["messages"][-1].tool_calls
        # 同一批工具（同一个 AI 消息里的多个 tool_calls）：进度载荷标出「同批 i/N」，
        # 让用户知道后面还有几步；后续异步调度器直接复用同一字段表达并行。
        # 消息 id 可能为空（部分上游不回填）→ 用「task_id:首个调用 id」兜底，
        # 保证多调用批次始终有稳定分组键。
        batch_group = str(
            getattr(state["messages"][-1], "id", "")
            or f"{state.get('task_id') or ''}:{tool_calls[0].get('id') if tool_calls else ''}"
        )
        batch_total = len(tool_calls)
        cancel_token = getattr(self.agent_config, "cancel_token", None)

        # 3.0 用户已点「停止」：工具节点不再执行任何工具，但必须为每个 tool_call
        # 补一条 ToolMessage 闭合消息序列（否则留下悬空 tool_calls，下一轮模型/严格
        # 供应商会拒收）。历史缺陷：停止只在 LLM 流里检查，已进入工具执行的浏览器
        # 动作仍会跑满 30 秒，用户看到「中断了但浏览器还在跑」。
        if cancel_token is not None and cancel_token.is_cancelled():
            self._publish_plan_stopped(state)
            return {
                "messages": self._cancelled_tool_messages(tool_calls),
                "pending_skill_prompts": self._deduplicate_pending_skill_prompts(
                    state.get("pending_skill_prompts") or []
                ),
                "authorized_tools": list(state.get("authorized_tools") or []),
                "denied_tools": list(state.get("denied_tools") or []),
                "loaded_skill_prompt_keys": list(state.get("loaded_skill_prompt_keys") or []),
                "todo_steps": list(state.get("todo_steps") or []),
                "approval_suspended": False,
            }

        # 3.1 批内调度：按资源冲突分轮（读可并行、写同资源串行），
        #     审批/状态变更/设备/媒体/技能类整批回退下方串行主循环。
        if len(tool_calls) >= 2:
            planned = self._plan_scheduled_rounds(
                tool_calls, tools_by_name, tools_by_alias, tool_policy
            )
            if planned is not None:
                rounds, hints = planned
                try:
                    from internal.core.agent.tool_metrics import record_schedule_batch
                    from internal.core.agent.tool_scheduling import has_scope_conflict

                    record_schedule_batch(
                        batch_size=len(tool_calls),
                        parallel=True,
                        rounds=len(rounds),
                        conflicts=has_scope_conflict(hints),
                    )
                except Exception:  # noqa: BLE001 - 指标失败不影响执行
                    logger.debug("记录调度指标失败", exc_info=True)
                logger.info(
                    "调度执行 %s 个工具：%s 轮（最大并行 %s）",
                    len(tool_calls),
                    len(rounds),
                    max(len(bucket) for bucket in rounds),
                )
                return self._run_scheduled_tools(
                    state,
                    tool_calls,
                    tools_by_name,
                    tools_by_alias,
                    tool_policy,
                    batch_group,
                    rounds,
                )
            try:
                from internal.core.agent.tool_metrics import record_schedule_batch

                record_schedule_batch(batch_size=len(tool_calls), parallel=False)
            except Exception:  # noqa: BLE001
                logger.debug("记录调度指标失败", exc_info=True)

        # 3.循环执行工具组装工具消息
        messages = []
        pending_skill_prompts = self._deduplicate_pending_skill_prompts(state.get("pending_skill_prompts") or [])
        pending_prompt_keys = {
            self._prompt_only_skill_identity_key(item)
            for item in pending_skill_prompts
            if isinstance(item, dict)
        }
        loaded_skill_prompt_keys = set(state.get("loaded_skill_prompt_keys") or [])
        # 会话级 checkpoint（thread_id = conv:<conversation_id>）会跨轮恢复 AgentState，
        # 因此「本轮已授权 / 本轮已拒绝」必须绑定当轮 task_id（每轮唯一），
        # 否则新一轮会继承上一轮的授权（安全）与拒绝（功能）——2026-10-09 浏览器实测。
        current_task_marker = f"@{state.get('task_id') or ''}"
        authorized_tools = list(state.get("authorized_tools") or [])
        denied_tools = list(state.get("denied_tools") or [])
        # 本轮最新待办（todo 工具结果的权威全量清单）：写回 state，最终回答时据此
        # 把「任务拆解」卡收口为已完成（与深度路径最终快照同语义）
        todo_steps = list(state.get("todo_steps") or [])
        todo_steps_updated = False
        clarification_pending = False
        hard_stop = False
        current_task_id = str(state.get("task_id") or "")
        if str(state.get("guard_task_id") or "") != current_task_id:
            # 新一轮（checkpoint 会跨轮恢复 state）：计数/停用/预算提示必须归零
            action_counts: dict[str, int] = {}
            blocked_tools: dict[str, str] = {}
            budget_warning_sent = False
            retrieval_counts: dict[str, int] = {}
            guard_task_id = current_task_id
        else:
            action_counts = dict(state.get("action_counts") or {})
            blocked_tools = dict(state.get("blocked_tools") or {})
            budget_warning_sent = bool(state.get("budget_warning_sent"))
            retrieval_counts = dict(state.get("retrieval_counts") or {})
            guard_task_id = current_task_id
        narration_actions = list(state.get("narration_actions") or [])
        narration_revision = int(state.get("narration_revision") or 0)
        for call_index, tool_call in enumerate(tool_calls):
            # 用户可能在上一批工具执行/确认等待期间点了停止：本批剩余工具不再执行，
            # 但必须逐个补 ToolMessage 闭合（见 _cancelled_tool_messages）。
            if cancel_token is not None and cancel_token.is_cancelled():
                messages.extend(self._cancelled_tool_messages(tool_calls[call_index:]))
                break
            # 4.创建智能体动作事件id并记录开始时间
            id = uuid.uuid4()
            start_at = time.perf_counter()
            confirmation_id = ""
            # 用户面进度：本轮已决定调用该工具，先上「进行中」（后续所有分支——成功/
            # 失败/被拦截/取消/超时/纠正/重放——都以同一 event_id 更新为终态），
            # 保证前端进度行状态机统一为 running → success/error。
            self._publish_tool_progress(
                state,
                id,
                tool_call,
                status=ProgressStatus.RUNNING,
                tool=tools_by_name.get(tool_call["name"]),
                display=build_tool_call_display_payload(
                    str(tool_call.get("name") or ""), tool_call.get("args")
                ),
                parallel_group=batch_group,
                parallel_index=call_index + 1,
                parallel_total=batch_total,
            )

            # 4.01 循环守卫（作用域停止，不做任务级 hard_stop）：
            # - 工具已通过 agent_directive 停用（如验证码拦截）：不再执行，把原因回灌模型；
            # - 同一动作签名重复超过 MAX_REPEATED_ACTIONS：不再执行，告诉模型「没有新进展」。
            # 这两类都不结束本轮，模型仍可换方案或向用户交接。
            tool_name = str(tool_call.get("name") or "")
            guard_reason, repeat_count, blocked_reason = self._evaluate_action_guard(
                action_counts, blocked_tools, tool_name, tool_call.get("args")
            )
            if guard_reason:
                blocked_payload = {
                    "ok": False,
                    "error_code": guard_reason,
                    "error": (
                        f"本轮已停用 {tool_name}："
                        + (
                            "本轮检索次数已用完，请基于已有材料作答。"
                            if blocked_reason == "retrieval_budget_exhausted"
                            else (
                                "上一次调用被拦截，需要人工处理后才能继续。"
                                if guard_reason == "tool_blocked"
                                else f"同一动作已重复 {repeat_count - 1} 次且没有产生新进展。"
                            )
                        )
                    ),
                    "retryable": False,
                    "agent_directive": {
                        "kind": "stop_signature" if guard_reason == "repeated_action" else "stop_tool",
                        "stop_tool": tool_name,
                        "reason": blocked_reason or "repeated_action",
                    },
                }
                messages.append(ToolMessage(
                    tool_call_id=tool_call["id"],
                    content=json.dumps(blocked_payload, ensure_ascii=False),
                    name=tool_name,
                ))
                self._publish_tool_progress(
                    state,
                    id,
                    tool_call,
                    status=ProgressStatus.ERROR,
                    tool=tools_by_name.get(tool_name),
                    reason="blocked",
                    duration_ms=0,
                )
                continue

            # 4.05 同轮检索预算：搜索/网页提取有上限，用尽后不再发网络请求，
            # 回灌「基于已有结果作答」的指令，避免模型无限换词重查（2026-11-02 实测
            # 3 条新闻触发 4 次搜索 + 多次抓取，55 秒无答案）。
            # 进展驱动预算：在判断本次调用前，先用**上一条工具结果**结算额度。
            # 放在这里是因为它对串行与并行批次都成立（模型循环中上一次工具结果的
            # ToolMessage 就是 state["messages"][-1]），且只有这一个入口——
            # 不必在每个工具执行分支各写一遍（历史上这类分支散落正是漂移源头）。
            if retrieval_counts and state.get("messages"):
                last_message = state["messages"][-1]
                last_tool_name = str(getattr(last_message, "name", "") or "")
                if last_tool_name:
                    retrieval_counts = credit_retrieval_progress(
                        retrieval_counts,
                        last_tool_name,
                        str(getattr(last_message, "content", "") or ""),
                    )
            retrieval_allowed, retrieval_counts = evaluate_retrieval_budget(
                retrieval_counts, tool_name
            )
            if not retrieval_allowed:
                blocked_tools[tool_name] = "retrieval_budget_exhausted"
                budget_payload = build_budget_exhausted_payload(tool_name, retrieval_counts)
                messages.append(ToolMessage(
                    tool_call_id=tool_call["id"],
                    content=json.dumps(budget_payload, ensure_ascii=False),
                    name=tool_name,
                ))
                self._publish_tool_progress(
                    state,
                    id,
                    tool_call,
                    status=ProgressStatus.ERROR,
                    tool=tools_by_name.get(tool_name),
                    reason="blocked",
                    duration_ms=0,
                )
                continue

            # 4.0 主动澄清：工具只产出结构化 user_action，不执行任何副作用；
            # 本轮立即结束，等用户补充信息后由下一条消息继续，避免模型问完还瞎猜着做。
            if tool_call["name"] == "request_clarification":
                clarification_tool = tools_by_name.get("request_clarification")
                try:
                    from internal.core.agent.tool_runtime import invoke_tool

                    clarification_result = (
                        invoke_tool(
                            clarification_tool,
                            tool_call.get("args") or {},
                            tool_name="request_clarification",
                            message_id=str(
                                getattr(self.agent_config, "message_id", "") or ""
                            ),
                            tool_call_id=str(tool_call.get("id") or ""),
                        )
                        if clarification_tool is not None
                        else ""
                    )
                except Exception as exc:
                    logger.warning("request_clarification 执行失败", exc_info=True)
                    clarification_result = f"主动澄清工具执行失败：{exc}"
                user_action = self._extract_user_action(clarification_result)
                question = str((user_action or {}).get("question") or "").strip()
                messages.append(ToolMessage(
                    tool_call_id=tool_call["id"],
                    content=(
                        clarification_result
                        if isinstance(clarification_result, str)
                        else json.dumps(clarification_result, ensure_ascii=False, default=str)
                    ),
                    name=tool_call["name"],
                ))
                self._publish_tool_progress(
                    state,
                    id,
                    tool_call,
                    status=ProgressStatus.SUCCESS,
                    tool=clarification_tool,
                    user_action=user_action,
                    display=build_tool_display_payload(
                        "request_clarification",
                        clarification_result,
                        tool_args=tool_call.get("args"),
                        duration_ms=int((time.perf_counter() - start_at) * 1000),
                    ),
                    parallel_group=batch_group,
                    parallel_index=call_index + 1,
                    parallel_total=batch_total,
                )
                if question:
                    # 澄清问题落 Redis：下一轮 Conductor 也能看到「上一轮在问什么」，
                    # 否则用户回复「确认删除」会被当新请求再次反问（2026-11-03 实测）。
                    try:
                        from internal.service.clarification_context_service import (
                            ClarificationContextService,
                        )

                        ClarificationContextService.remember(
                            getattr(self.agent_config, "conversation_id", ""),
                            question,
                            (user_action or {}).get("options") if isinstance(user_action, dict) else [],
                        )
                    except Exception:
                        logger.warning("记录澄清上下文失败（不阻断对话）", exc_info=True)
                    # 模型有时先把完整回答流出来，再把同一段文字作为澄清问题提交；
                    # 澄清卡会截断主流式回答（用户看到半句）。若问题是已流内容的续写，
                    # 把剩余部分补成一条 AGENT_MESSAGE，保证正文完整。
                    ai_content = str(
                        getattr(state["messages"][-1], "content", "") or ""
                    ).strip()
                    if ai_content and question.startswith(ai_content):
                        remainder = question[len(ai_content):].lstrip()
                        if remainder:
                            self.agent_queue_manager.publish(
                                state["task_id"],
                                AgentThought(
                                    id=uuid.uuid4(),
                                    task_id=state["task_id"],
                                    event=QueueEvent.AGENT_MESSAGE.value,
                                    thought="",
                                    message=messages_to_dict(
                                        state["messages"] + messages
                                    ),
                                    answer=remainder,
                                    latency=0,
                                ),
                            )
                    self.agent_queue_manager.publish(state["task_id"], AgentThought(
                        id=id,
                        task_id=state["task_id"],
                        event=QueueEvent.AGENT_ACTION.value,
                        observation=f"需要你补充信息：{question}",
                        tool=tool_call["name"],
                        tool_input=redact_tool_input(tool_call["name"], tool_call.get("args") or {}),
                        latency=(time.perf_counter() - start_at),
                    ))
                    clarification_pending = True
                    # AGENT_END：本轮到此结束，必须发终态事件释放流。
                    # 缺这一步的后果（2026-11-30 生产 run 71c736cc 实测）：
                    # AgentQueueManager.stop_listen() 只在终态事件里被调用，
                    # 图走到 END 但不发终态 → BaseAgent.stream() 的 listen() 空转，
                    # 每 10s 发一次心跳「系统自动化任务执行中，请稍候」，
                    # 默认上限 86400s（24 小时）；后台模式（Celery 单 worker）
                    # 下会把整个对话队列堵死。审批挂起分支一直有这一步，澄清漏了。
                    self.agent_queue_manager.publish(state["task_id"], AgentThought(
                        id=uuid.uuid4(),
                        task_id=state["task_id"],
                        event=QueueEvent.AGENT_END.value,
                    ))
                    # 同一批里剩余的工具一律不执行，并用 ToolMessage 闭合，避免悬空 tool_calls。
                    for pending_call in tool_calls[call_index + 1:]:
                        messages.append(ToolMessage(
                            tool_call_id=pending_call["id"],
                            content="因等待用户补充信息，本轮未执行该工具。",
                            name=pending_call["name"],
                        ))
                    break
                # 问题为空/工具不可用：已写入错误 ToolMessage，继续下一个工具，不重复执行。
                continue

            # 4.0 崩溃恢复重放/核实（进程级 checkpoint 登记表）：
            # - 已登记 done（崩溃前执行完）：不重放执行，直接重放登记的结果；
            # - 登记 running（崩溃在工具执行中）：工具副作用可能已发生且结果未知，
            #   不盲目重放；构造「结果未知」ToolMessage 让 LLM 核实后决策。
            # 仅在启用 checkpoint 时启用（登记表命名空间 = 稳定 thread_id）。
            replayed_registered_result = self._lookup_registered_tool_result(tool_call)
            if replayed_registered_result is not None:
                messages.append(ToolMessage(
                    tool_call_id=tool_call["id"],
                    content=replayed_registered_result,
                    name=tool_call["name"],
                ))
                self.agent_queue_manager.publish(state["task_id"], AgentThought(
                    id=id,
                    task_id=state["task_id"],
                    event=(
                        QueueEvent.DATASET_RETRIEVAL.value
                        if tool_call["name"] in {
                            getattr(tool_policy, "dataset_retrieval_tool_name", "dataset_retrieval"),
                            "search_knowledge_base",
                            "recall_dataset",
                        }
                        else QueueEvent.AGENT_ACTION.value
                    ),
                    observation=self._build_user_visible_tool_result(
                        tool_call["name"],
                        replayed_registered_result,
                    ),
                    tool=tool_call["name"],
                    tool_input=tool_call["args"],
                    latency=(time.perf_counter() - start_at),
                ))
                # 用户面进度：崩溃重放（未重复执行）也应在步骤流中体现为已完成
                self._publish_tool_progress(
                    state,
                    id,
                    tool_call,
                    status=ProgressStatus.SUCCESS,
                    tool=tools_by_name.get(tool_call["name"]),
                    reason="replayed",
                    duration_ms=int((time.perf_counter() - start_at) * 1000),
                )
                continue

            if self._is_crash_interrupted_tool(tool_call):
                unknown_result = (
                    f"工具 {tool_call['name']} 的调用在此前执行中被进程中断，"
                    "无法确认是否已生效（结果未知）。"
                    "请先用只读/核实类工具确认该操作的实际结果："
                    "若已生效且结果完整，请基于该结果继续，不要再重复执行本工具；"
                    "若确认未生效或结果不完整，再重新执行本工具。"
                )
                from internal.core.agent.tool_execution_registry import mark_unknown

                mark_unknown(
                    self._registry_redis_client(),
                    self._tool_registry_thread_id(),
                    str(tool_call.get("id", "")),
                    tool_call["name"],
                )
                messages.append(ToolMessage(
                    tool_call_id=tool_call["id"],
                    content=unknown_result,
                    name=tool_call["name"],
                ))
                self.agent_queue_manager.publish(state["task_id"], AgentThought(
                    id=id,
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_ACTION.value,
                    observation=unknown_result,
                    tool=tool_call["name"],
                    tool_input=tool_call["args"],
                    latency=(time.perf_counter() - start_at),
                ))
                # 用户面进度：上次执行被进程中断，结果未知，需要核实
                self._publish_tool_progress(
                    state,
                    id,
                    tool_call,
                    status=ProgressStatus.ERROR,
                    tool=tools_by_name.get(tool_call["name"]),
                    reason="interrupted",
                    duration_ms=int((time.perf_counter() - start_at) * 1000),
                )
                continue

            tool: Any = None
            invoke_started_at: float | None = None
            tool_failed = False
            try:
                # 5.获取工具并调用工具
                tool = self._resolve_tool(tool_call["name"], tools_by_name, tools_by_alias)
                if tool is None:
                    raise LookupError(self._build_tool_not_found_result(tool_call["name"], tools_by_name))

                if tool_policy.is_dangerous_tool(tool_call["name"]):
                    tool_result = "危险工具禁止自动调用，请联系管理员处理"
                    self.agent_queue_manager.publish(state["task_id"], AgentThought(
                        id=id,
                        task_id=state["task_id"],
                        event=QueueEvent.AGENT_ACTION.value,
                        observation=tool_result,
                        tool=tool_call["name"],
                        tool_input=tool_call["args"],
                        latency=(time.perf_counter() - start_at),
                    ))
                    # 用户面进度：被安全策略拦截，未执行
                    self._publish_tool_progress(
                        state,
                        id,
                        tool_call,
                        status=ProgressStatus.ERROR,
                        tool=tool,
                        reason="blocked",
                        duration_ms=int((time.perf_counter() - start_at) * 1000),
                    )
                    messages.append(ToolMessage(
                        tool_call_id=tool_call["id"],
                        content=tool_result,
                        name=tool_call["name"],
                    ))
                    continue

                # 本轮已被用户取消/等待超时的工具：不再重复弹审批卡与等待（模型常被拒后重试，
                # 历史缺陷：每次重试都重新等待 600s，实测一轮被拖到 21 分钟）
                if f"{tool_call['name']}{current_task_marker}" in denied_tools:
                    tool_result = (
                        f"本轮该操作（{self._describe_tool_action(tool_call['name'])}）"
                        "已被用户取消或授权超时，本次未再请求授权。"
                        "请改用无需授权的方案，或直接告知用户需要授权后再试。"
                    )
                    self.agent_queue_manager.publish(state["task_id"], AgentThought(
                        id=id,
                        task_id=state["task_id"],
                        event=QueueEvent.AGENT_ACTION.value,
                        observation=tool_result,
                        tool=tool_call["name"],
                        tool_input=tool_call["args"],
                        latency=(time.perf_counter() - start_at),
                    ))
                    self._publish_tool_progress(
                        state,
                        id,
                        tool_call,
                        status=ProgressStatus.ERROR,
                        tool=tool,
                        reason="cancelled",
                        duration_ms=int((time.perf_counter() - start_at) * 1000),
                    )
                    messages.append(ToolMessage(
                        tool_call_id=tool_call["id"],
                        content=tool_result,
                        name=tool_call["name"],
                    ))
                    continue

                # requires_confirmation 按入参分档：computer_action 的纯观察动作
                # （screenshot/capture/list_*）零写入零焦点影响，免确认不弹窗，
                # 避免 GUI 任务每一步观察都被确认打断。
                if tool_policy.requires_confirmation(tool_call["name"], tool_call.get("args")):
                    account_id = (
                        getattr(self.agent_config, "user_id", None)
                        or getattr(state, "user_id", None)
                        or getattr(state, "account_id", None)
                    )
                    always_confirm = tool_policy.always_requires_confirmation(
                        tool_call["name"]
                    )
                    already_authorized = (
                        f"{tool_call['name']}{current_task_marker}" in authorized_tools
                        and not always_confirm
                    )
                    review_decision = None
                    if not already_authorized:
                        # B-7 行动审查（规则引擎 + 独立模型兜底）：用户按「后果」授权，
                        # 授权通过才自动放行；拒绝或需确认都不绕过原确认链路。
                        review_decision = self._review_tool_action(
                            state, tool_call, tool_policy
                        )
                    if review_decision is not None and review_decision.denied:
                        tool_result = f"操作被安全策略阻止：{review_decision.reason}"
                        self.agent_queue_manager.publish(state["task_id"], AgentThought(
                            id=id,
                            task_id=state["task_id"],
                            event=QueueEvent.AGENT_ACTION.value,
                            observation=tool_result,
                            tool=tool_call["name"],
                            tool_input=tool_call["args"],
                            latency=(time.perf_counter() - start_at),
                        ))
                        self._publish_tool_progress(
                            state,
                            id,
                            tool_call,
                            status=ProgressStatus.ERROR,
                            tool=tool,
                            reason="denied",
                            duration_ms=int((time.perf_counter() - start_at) * 1000),
                        )
                        messages.append(ToolMessage(
                            tool_call_id=tool_call["id"],
                            content=tool_result,
                            name=tool_call["name"],
                        ))
                        continue
                    if review_decision is not None and review_decision.allowed:
                        if not tool_policy.always_requires_confirmation(tool_call["name"]):
                            authorized_tools.append(
                                f"{tool_call['name']}{current_task_marker}"
                            )
                        already_authorized = True
                    if not already_authorized:
                        confirmation = self._create_tool_confirmation(
                            state,
                            tool_call,
                            tool_policy,
                            review_decision=review_decision,
                        )
                        if confirmation is None:
                            # 确认机制创建失败时阻止执行，不允许高风险工具绕过确认直接执行
                            tool_result = f"高风险工具 {tool_call['name']} 确认机制不可用，已阻止执行"
                            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                                id=id,
                                task_id=state["task_id"],
                                event=QueueEvent.AGENT_ACTION.value,
                                observation=tool_result,
                                tool=tool_call["name"],
                                tool_input=tool_call["args"],
                                latency=(time.perf_counter() - start_at),
                            ))
                            # 用户面进度：确认机制不可用，按安全默认拦截
                            self._publish_tool_progress(
                                state,
                                id,
                                tool_call,
                                status=ProgressStatus.ERROR,
                                tool=tool,
                                reason="blocked",
                                duration_ms=int((time.perf_counter() - start_at) * 1000),
                            )
                            messages.append(ToolMessage(
                                tool_call_id=tool_call["id"],
                                content=tool_result,
                                name=tool_call["name"],
                            ))
                            continue
                        confirmation_id = str(confirmation.get("id", ""))
                        summary = self._build_confirmation_summary(
                            tool_call["name"],
                            tool_call["args"],
                        )
                        # 用户面文案以「可读动作」为主（工具名属技术细节），
                        # 确认ID 仍保留在 observation 中供前端兜底解析（见 chat-stream.ts）。
                        action_label = self._describe_tool_action(tool_call["name"])
                        self.agent_queue_manager.publish(state["task_id"], AgentThought(
                            id=id,
                            task_id=state["task_id"],
                            event=QueueEvent.TOOL_CONFIRMATION_REQUIRED.value,
                            thought=f"需要你确认：{action_label}。",
                            observation=(
                                f"需要你确认：{action_label}（工具：{tool_call['name']}）。"
                                f"确认ID: {confirmation_id}。"
                                "确认后我会继续执行，并在执行前给出可读计划。"
                            ),
                            tool=tool_call["name"],
                            tool_input=redact_tool_input(tool_call["name"], tool_call.get("args") or {}),
                            confirmation_id=confirmation_id,
                            confirmation_status="pending",
                            execution_summary=summary,
                            risk_level=str(confirmation.get("risk_level") or ""),
                            grantable=bool(confirmation.get("grantable")),
                            latency=(time.perf_counter() - start_at),
                        ))
                        decision = self._wait_for_confirmation(
                            confirmation_id,
                            account_id=account_id,
                            state=state,
                        )
                        if decision == "suspend":
                            # 阶段 2b：登记挂起，收口本轮（不执行、不自动继续）。
                            # 未决工具调用必须以 ToolMessage 闭合——否则留下悬空
                            # tool_calls，复活轮或严格供应商会拒收该消息序列。
                            messages.append(ToolMessage(
                                tool_call_id=tool_call["id"],
                                content=(
                                    f"高风险工具 {tool_call['name']} 等待用户确认，"
                                    "本轮已暂停执行（尚未执行）。"
                                    "用户确认后将自动继续。"
                                ),
                                name=tool_call["name"],
                            ))
                            for pending_call in tool_calls[call_index + 1:]:
                                messages.append(ToolMessage(
                                    tool_call_id=pending_call["id"],
                                    content=(
                                        f"因前序工具等待用户确认、本轮已暂停，"
                                        f"工具 {pending_call['name']} 未执行。"
                                    ),
                                    name=pending_call["name"],
                                ))
                            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                                id=id,
                                task_id=state["task_id"],
                                event=QueueEvent.TOOL_CONFIRMATION_REQUIRED.value,
                                thought="等待用户确认，Agent 已暂停本轮执行。",
                                observation=(
                                    f"高风险工具 {tool_call['name']} 等待用户确认，"
                                    "本轮已暂停；确认后将自动继续。"
                                ),
                                tool=tool_call["name"],
                                tool_input=tool_call["args"],
                                confirmation_id=confirmation_id,
                                # 确认记录仍为 pending：卡片保持可操作
                                confirmation_status="pending",
                                execution_summary="等待用户确认中，Agent 已暂停本轮",
                                latency=(time.perf_counter() - start_at),
                            ))
                            # 用户面进度：挂起（等待你确认）——既非失败也非完成
                            self._publish_tool_progress(
                                state,
                                id,
                                tool_call,
                                status=ProgressStatus.PENDING,
                                tool=tool,
                                reason="suspended",
                                duration_ms=int((time.perf_counter() - start_at) * 1000),
                            )
                            notice = (
                                f"该操作需要你的确认，我已暂停本轮执行。"
                                f"请在审批中心确认「{resolve_tool_label(tool_call['name'], tool)}」后，"
                                "我会自动继续完成任务。"
                            )
                            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                                id=uuid.uuid4(),
                                task_id=state["task_id"],
                                event=QueueEvent.AGENT_MESSAGE.value,
                                thought="",
                                message=messages_to_dict(state["messages"] + messages),
                                answer=notice,
                                latency=(time.perf_counter() - start_at),
                            ))
                            # AGENT_END：结束本轮流（释放 worker），复用最大迭代分支同款收尾
                            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                                id=uuid.uuid4(),
                                task_id=state["task_id"],
                                event=QueueEvent.AGENT_END.value,
                            ))
                            return {
                                "messages": messages,
                                "pending_skill_prompts": pending_skill_prompts,
                                "authorized_tools": authorized_tools,
                                "denied_tools": denied_tools,
                                "loaded_skill_prompt_keys": list(loaded_skill_prompt_keys),
                                "approval_suspended": True,
                            }
                        if decision == "cancelled":
                            tool_result = (
                                f"已按你的选择取消：{self._describe_tool_action(tool_call['name'])}（未执行）。"
                            )
                            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                                id=id,
                                task_id=state["task_id"],
                                event=QueueEvent.TOOL_CONFIRMATION_REQUIRED.value,
                                thought="用户已取消工具执行。",
                                observation=tool_result,
                                tool=tool_call["name"],
                                tool_input=tool_call["args"],
                                confirmation_id=confirmation_id,
                                confirmation_status="cancelled",
                                execution_summary="用户已取消执行",
                                latency=(time.perf_counter() - start_at),
                            ))
                            # 用户面进度：用户主动取消
                            self._publish_tool_progress(
                                state,
                                id,
                                tool_call,
                                status=ProgressStatus.ERROR,
                                tool=tool,
                                reason="cancelled",
                                duration_ms=int((time.perf_counter() - start_at) * 1000),
                            )
                            # 登记「本轮已拒绝」：模型重试时不再弹卡/不再等 600s
                            denied_marker = f"{tool_call['name']}{current_task_marker}"
                            if denied_marker not in denied_tools:
                                denied_tools.append(denied_marker)
                            messages.append(ToolMessage(
                                tool_call_id=tool_call["id"],
                                content=tool_result,
                                name=tool_call["name"],
                            ))
                            continue
                        if decision == "timeout":
                            self._update_confirmation_summary(
                                confirmation_id,
                                "等待用户确认超时，已按安全默认取消执行",
                                status="cancelled",
                            )
                            tool_result = (
                                f"等待确认超时，已按安全默认取消：{self._describe_tool_action(tool_call['name'])}（未执行）。"
                            )
                            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                                id=id,
                                task_id=state["task_id"],
                                event=QueueEvent.TOOL_CONFIRMATION_REQUIRED.value,
                                thought="等待用户确认超时，已按安全默认取消。",
                                observation=tool_result,
                                tool=tool_call["name"],
                                tool_input=tool_call["args"],
                                confirmation_id=confirmation_id,
                                confirmation_status="cancelled",
                                execution_summary="等待用户确认超时，已按安全默认取消执行",
                                latency=(time.perf_counter() - start_at),
                            ))
                            # 用户面进度：等待授权超时，按安全默认取消
                            self._publish_tool_progress(
                                state,
                                id,
                                tool_call,
                                status=ProgressStatus.ERROR,
                                tool=tool,
                                reason="timeout",
                                duration_ms=int((time.perf_counter() - start_at) * 1000),
                            )
                            # 登记「本轮已拒绝」：模型重试时不再弹卡/不再等 600s
                            denied_marker = f"{tool_call['name']}{current_task_marker}"
                            if denied_marker not in denied_tools:
                                denied_tools.append(denied_marker)
                            messages.append(ToolMessage(
                                tool_call_id=tool_call["id"],
                                content=tool_result,
                                name=tool_call["name"],
                            ))
                            continue
                        if decision.startswith("redirect:"):
                            # mid-turn redirect：不执行原动作，把纠正消息注入当前轮。
                            redirect_message = decision[len("redirect:"):]
                            state["messages"] = list(state.get("messages") or []) + [
                                HumanMessage(content=redirect_message)
                            ]
                            tool_result = (
                                f"已收到用户执行中纠正，取消本次 {tool_call['name']} 执行，"
                                "将按新指令重新规划。"
                            )
                            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                                id=id,
                                task_id=state["task_id"],
                                event=QueueEvent.AGENT_ACTION.value,
                                observation=tool_result,
                                tool=tool_call["name"],
                                tool_input=tool_call["args"],
                                confirmation_id=confirmation_id,
                                confirmation_status="cancelled",
                                execution_summary=redirect_message,
                                latency=(time.perf_counter() - start_at),
                            ))
                            # 用户面进度：用户纠正指令，本次工具调用被放弃
                            self._publish_tool_progress(
                                state,
                                id,
                                tool_call,
                                status=ProgressStatus.ERROR,
                                tool=tool,
                                reason="redirected",
                                duration_ms=int((time.perf_counter() - start_at) * 1000),
                            )
                            messages.append(ToolMessage(
                                tool_call_id=tool_call["id"],
                                content=tool_result,
                                name=tool_call["name"],
                            ))
                            continue
                        # 资金/不可逆删除等硬规则不进入轮内授权缓存：
                        # 用户批准的是「这一次」，下一次调用必须重新确认。
                        if review_decision is None or review_decision.cacheable:
                            authorized_tools.append(
                                f"{tool_call['name']}{current_task_marker}"
                            )

                # 用户面进度：开始执行该工具（完成后以同一 event_id 原地更新为 success/error）
                invoke_started_at = time.perf_counter()

                # 登记工具执行开始（running）：进程在此之后崩溃时，恢复流程能识别
                # 「工具已发起但结果未知」，由 LLM 核实后决策，而非盲目重放。
                if self._tool_registry_thread_id():
                    from internal.core.agent.tool_execution_registry import mark_running

                    mark_running(
                        self._registry_redis_client(),
                        self._tool_registry_thread_id(),
                        str(tool_call.get("id", "")),
                        tool_call["name"],
                        tool_call.get("args"),
                    )

                # 向支持会话元数据的 OS 文件工具补齐会话上下文（与 requester 同为实例绑定）：
                # 工具类通常在会话边界之外预构建（只带 requester），conversation_turn 只在
                # agent 执行时可见；这里在 invoke 前把轮次/会话标识绑到工具实例，
                # os_file_task/os_snapshot 的 _run 据此把 conversation_turn 写入 worker
                # 快照 manifest，rollback_turn 才能按用户消息轮批量回滚。
                if tool_call["name"] in {"os_file_task", "os_snapshot"}:
                    self._bind_tool_session_context(tool, state)
                # 浏览器动作是阻塞调用：把本轮停止令牌绑到工具，用户点停止时
                # 工具看门狗会发 cancel 关闭 worker 页面（否则会跑满 30s 超时）。
                self._bind_tool_cancel_token(tool, state)

                # 终端增量输出：注入 emitter（工具经 /exec_stream 边跑边回传 stdout/stderr），
                # 非终端工具/独立调用 emitter 为 None，工具自动回退一次性 /exec。
                emitter = self._build_tool_output_emitter(
                    state,
                    id,
                    tool_call,
                    batch_group=batch_group,
                    parallel_index=call_index + 1,
                    parallel_total=batch_total,
                )
                # 后台任务注册器：工具启动 background 命令后，watcher 轮询状态并回投进度
                registrar = self._build_tool_background_registrar(
                    state,
                    id,
                    tool_call,
                    batch_group=batch_group,
                    parallel_index=call_index + 1,
                    parallel_total=batch_total,
                )
                emitter_token = set_tool_output_emitter(emitter)
                registrar_token = set_background_task_registrar(registrar)
                execution_target = getattr(
                    self.agent_config, "execution_target", None
                )
                target_token = (
                    set_execution_target(execution_target)
                    if execution_target is not None
                    else None
                )
                subagent_host = getattr(self.agent_config, "subagent_host", None)
                subagent_token = (
                    set_subagent_host(subagent_host)
                    if subagent_host is not None
                    else None
                )
                try:
                    tool_result = self._invoke_tool_with_retry(
                        tool,
                        tool_call,
                        cancel_token=cancel_token,
                        message_id=str(
                            getattr(self.agent_config, "message_id", "") or ""
                        ),
                    )
                finally:
                    reset_tool_output_emitter(emitter_token)
                    reset_background_task_registrar(registrar_token)
                    reset_execution_target(target_token)
                    reset_subagent_host(subagent_token)

                # 结构化失败（工具返回 {"ok": false, "error": ...} 而非抛异常）：
                # 卡片必须显示失败。历史缺陷：设备未选择/参数校验失败都被渲染成
                # 「已完成」，用户看到成功卡却没有任何结果（2026-11-03 走查）。
                if not tool_failed:
                    failure_info = classify_tool_payload(
                        tool_result, tool_name=tool_call["name"]
                    )
                    if failure_info is not None:
                        tool_failed = True

                # 工具执行成功：登记 done + 结果。崩溃恢复时重放此结果（不重复执行）。
                if self._tool_registry_thread_id():
                    from internal.core.agent.tool_execution_registry import mark_done

                    mark_done(
                        self._registry_redis_client(),
                        self._tool_registry_thread_id(),
                        str(tool_call.get("id", "")),
                        tool_call["name"],
                        tool_result,
                    )
            except LookupError as e:
                tool_failed = True
                tool_result = str(e)
            except Exception as e:
                tool_failed = True
                if tool_policy.is_hard_fail_tool(tool_call["name"]):
                    self._publish_tool_progress(
                        state,
                        id,
                        tool_call,
                        status=ProgressStatus.ERROR,
                        tool=tool,
                        reason="error",
                        duration_ms=(
                            int((time.perf_counter() - invoke_started_at) * 1000)
                            if invoke_started_at is not None
                            else 0
                        ),
                    )
                    self.agent_queue_manager.publish_failure(
                        state["task_id"],
                        e,
                        context=f"{tool_call['name']}执行失败",
                    )
                    raise
                # 6.添加错误工具信息
                tool_result = f"工具执行出错: {str(e)}"

            if tool_failed:
                # 失败换同类（披露式）：附上本轮已挂载的同类工具，让模型下一轮有依据
                # 换工具，而不是反复调用同一个失败工具（实测案例：同一失败工具连调
                # 4 次把迭代预算耗尽）。只披露、不自动替换——是否该换依赖任务语义，
                # 交模型判断；且替代从**已挂载**工具中选，零新增权限面。
                #
                # 例外：工具明确声明 hard_stop（依赖能力不可用）时不追加——
                # str(tool_result) 会把结构化 payload 变成 repr，导致后续
                # _extract_hard_stop_answer 解析失败、整轮继续跑（实测：hard_stop
                # 信号被吞掉、同批剩余工具照常执行、hard_stop 断言失败）。
                # 「停止」语义优先于「换工具」。
                if not self._extract_hard_stop_answer(tool_result):
                    tool_result = self._append_alternative_tool_hint(
                        str(tool_result), str(tool_call.get("name") or "")
                    )

            # 用户面进度：工具执行结果（与上面 running 同一 event_id）
            if tool_failed or invoke_started_at is not None:
                tool_duration_ms = (
                    int((time.perf_counter() - invoke_started_at) * 1000)
                    if invoke_started_at is not None
                    else 0
                )
                # 后台任务「启动成功」：工具调用本身成功，但任务仍在跑——进度保持
                # running，由 watcher 在任务结束时更新为 success/error（否则卡片会
                # 先闪一下「已完成」再变回运行中）。
                background_started = False
                if not tool_failed:
                    parsed_tool_result: Any = None
                    if isinstance(tool_result, str):
                        try:
                            parsed_tool_result = json.loads(tool_result)
                        except Exception:  # noqa: BLE001 - 非 JSON 结果不是后台声明
                            parsed_tool_result = None
                    elif isinstance(tool_result, dict):
                        parsed_tool_result = tool_result
                    if (
                        isinstance(parsed_tool_result, dict)
                        and parsed_tool_result.get("background")
                        and str(parsed_tool_result.get("status") or "") == "running"
                    ):
                        background_started = True
                tool_display = build_tool_display_payload(
                    str(tool_call.get("name") or ""),
                    tool_result,
                    tool_args=tool_call.get("args"),
                    duration_ms=tool_duration_ms,
                )
                self._publish_tool_progress(
                    state,
                    id,
                    tool_call,
                    status=(
                        ProgressStatus.ERROR
                        if tool_failed
                        else (
                            ProgressStatus.RUNNING
                            if background_started
                            else ProgressStatus.SUCCESS
                        )
                    ),
                    tool=tool,
                    reason="error" if tool_failed else "",
                    duration_ms=0 if background_started else tool_duration_ms,
                    # 命令/目录/退出码/输出预览：终端与沙箱卡片的正文来源
                    display=tool_display,
                    parallel_group=batch_group,
                    parallel_index=call_index + 1,
                    parallel_total=batch_total,
                    # 工具声明「需要用户做个动作」（如平台登录）→ 提升到进度载荷，
                    # 前端渲染成对话内可点击卡片
                    user_action=self._extract_user_action(tool_result),
                    # 工具声明「可视化作业面」（如出片草稿）→ 前端打开右侧工作台
                    workbench=self._extract_workbench(tool_result),
                    # 工具声明「磁盘作业面板」（清理/搬家/整理）→ 前端渲染现状 + 操作卡
                    disk_card=self._extract_disk_card(tool_result),
                )
                if not background_started:
                    narration_actions.append({
                        "tool_label": resolve_tool_label(
                            str(tool_call.get("name") or ""), tool
                        ),
                        "status": "error" if tool_failed else "success",
                        "summary": str((tool_display or {}).get("summary") or ""),
                        "tool_kind": str((tool_display or {}).get("tool_kind") or ""),
                    })

            # 任务拆解卡：todo 是产品内待办唯一权威，成功执行后按**结果中的全量清单**
            # （合并后的权威状态）镜像 plan 进度，并记录供本轮收尾快照收口。
            if not tool_failed and tool_call["name"] == "todo":
                latest_todo_items = parse_todo_tool_result(tool_result)
                if latest_todo_items:
                    todo_steps = latest_todo_items
                    todo_steps_updated = True
                    plan_thought = build_plan_progress_from_todo_result(
                        task_id=state["task_id"],
                        result=tool_result,
                    )
                    if plan_thought is not None:
                        self.agent_queue_manager.publish(state["task_id"], plan_thought)

            public_tool_result = tool_result
            prompt_lease = None
            if self._is_prompt_only_skill_loader_tool(tool_call["name"]):
                public_tool_result, prompt_lease = self._build_prompt_only_skill_loader_result(tool_result)
                if prompt_lease:
                    prompt_key = self._prompt_only_skill_identity_key(prompt_lease)
                    if (
                        prompt_key
                        and prompt_key not in pending_prompt_keys
                        and prompt_key not in loaded_skill_prompt_keys
                    ):
                        pending_skill_prompts.append(prompt_lease)
                        pending_prompt_keys.add(prompt_key)
                        loaded_skill_prompt_keys.add(prompt_key)

            serialized_tool_result = (
                public_tool_result
                if isinstance(public_tool_result, str)
                else json.dumps(public_tool_result, ensure_ascii=False, default=str)
            )
            # 工具可声明作用域停止（如验证码拦截）：只停用该工具，不结束整轮；
            # 模型仍可换方案或把人工验证步骤交接给用户。
            directive = self._extract_agent_directive(public_tool_result)
            if directive:
                stop_tool = str(directive.get("stop_tool") or "").strip()
                if str(directive.get("kind") or "") == "handoff":
                    # 浏览器人工接管：创建确认并等待用户完成验证码/登录，
                    # 用户点「继续」后同一轮继续（不结束任务）。
                    serialized_tool_result, handoff_completed = (
                        self._handle_browser_handoff(
                            state=state,
                            tool_call=tool_call,
                            tool_policy=tool_policy,
                            public_tool_result=public_tool_result,
                            account_id=account_id,
                            tool_call_id=id,
                            latency=time.perf_counter() - start_at,
                        )
                    )
                    if not handoff_completed and stop_tool:
                        blocked_tools[stop_tool] = "handoff_not_completed"
                elif stop_tool:
                    blocked_tools[stop_tool] = str(directive.get("reason") or "blocked")
            user_visible_tool_result = self._build_user_visible_tool_result(
                tool_call["name"],
                serialized_tool_result,
            )
            # 软时间预算：接近硬上限时提示模型收尾（不打断执行；硬截止由看门狗负责）。
            soft_deadline = float(getattr(self.agent_config, "soft_deadline", 0) or 0)
            if not budget_warning_sent and soft_deadline > 0 and time.monotonic() >= soft_deadline:
                budget_warning_sent = True
                serialized_tool_result = (
                    serialized_tool_result
                    + "\n\n[系统提示] 本轮已用掉大部分执行时间，请优先收尾："
                    "给出当前已完成的结果与下一步；需要更多时间请让用户回复「继续」。"
                )

            # 工具输出注入观测（外发内容入上下文前的隐患采集）：命中只记日志，
            # 不修改内容、不拦截调用——关键词式检测误报会打断正常任务（用户可能
            # 确实要求处理含「ignore previous instructions」字样的文本）。
            self._observe_tool_output_injection(
                output=serialized_tool_result,
                tool_name=str(tool_call.get("name") or ""),
                task_id=str(state.get("task_id") or ""),
            )

            # 7.将工具消息添加到消息列表中
            # 视觉闭环：GUI/浏览器/绘图类工具返回的截图提升为图片块（受每轮预算限制），
            # 模型才能"看图选号"；不支持视觉的模型自动退化为纯文本。
            messages.append(ToolMessage(
                tool_call_id=tool_call["id"],
                content=self._build_tool_message_content(
                    serialized_tool_result, budget=tool_image_budget
                ),
                name=tool_call["name"],
            ))

            # 7.判断执行工具的名字，提交不同事件，涵盖智能体动作以及知识库检索
            # 注意：LLM 实际输出的工具名可能是 search_knowledge_base（检索工具注册名），
            # 也可能是 dataset_retrieval / recall_dataset 等历史别名，统一归一到知识库检索事件
            event = (
                QueueEvent.DATASET_RETRIEVAL.value
                if tool_call["name"] in {
                    tool_policy.dataset_retrieval_tool_name,
                    "search_knowledge_base",
                    "recall_dataset",
                }
                else QueueEvent.AGENT_ACTION.value
            )
            tool_id_value, tool_source_type = tool_identity_of(tool)
            self.agent_queue_manager.publish(state["task_id"], AgentThought(
                id=id,
                task_id=state["task_id"],
                event=event,
                observation=user_visible_tool_result,
                tool=tool_call["name"],
                tool_input=tool_call["args"],
                tool_id=tool_id_value,
                source_type=tool_source_type,
                confirmation_id=confirmation_id or "",
                latency=(time.perf_counter() - start_at),
            ))

            # 工具明确声明「依赖能力不可用」（如桌面端离线）：立即结束本轮，
            # 不再让模型拿终端/沙箱/静态抓取绕路。仅靠提示词不足以约束模型，
            # 必须在循环层收口（2026-10-31 实测：模型收到停止指令后仍继续调工具）。
            hard_stop_answer = self._extract_hard_stop_answer(tool_result)
            if hard_stop_answer:
                messages.extend(
                    self._cancelled_tool_messages(
                        tool_calls[call_index + 1:],
                        reason="因依赖能力不可用，本批剩余工具未执行。",
                    )
                )
                self.agent_queue_manager.publish(state["task_id"], AgentThought(
                    id=uuid.uuid4(),
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_MESSAGE.value,
                    thought="",
                    message=messages_to_dict(state["messages"] + messages),
                    answer=hard_stop_answer,
                    latency=0,
                ))
                self.agent_queue_manager.publish(state["task_id"], AgentThought(
                    id=uuid.uuid4(),
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_END.value,
                ))
                hard_stop = True
                break

            # 工具执行期间用户点了停止：不再执行本批剩余工具，并为它们补闭合消息。
            # 当前工具的结果已写入 messages，保留现场供后续审计/历史回看。
            if cancel_token is not None and cancel_token.is_cancelled():
                messages.extend(self._cancelled_tool_messages(tool_calls[call_index + 1:]))
                break

        try:
            from internal.core.context_compression import compress_langchain_tool_messages

            compress_langchain_tool_messages(messages, protect_recent=0)
        except Exception:
            logger.exception("context compression skipped for agent tool messages")

        # 异步思考摘要：本批工具全部结束后触发一次，快照是整轮动作台账
        # （串行与调度路径共用同一实现，避免两套摘要逻辑）。
        narration_revision = self._schedule_turn_narration(
            state,
            narration_actions=narration_actions,
            todo_steps=todo_steps,
            narration_revision=narration_revision,
            blocked=clarification_pending or hard_stop,
        )

        messages = self._apply_tool_result_policy(messages, self.agent_config)

        return {
            "messages": messages,
            "pending_skill_prompts": pending_skill_prompts,
            "authorized_tools": authorized_tools,
            "denied_tools": denied_tools,
            "loaded_skill_prompt_keys": list(loaded_skill_prompt_keys),
            "todo_steps": todo_steps,
            "todo_steps_updated": todo_steps_updated,
            "clarification_pending": clarification_pending,
            "hard_stop": hard_stop,
            "action_counts": action_counts,
            "blocked_tools": blocked_tools,
            "retrieval_counts": retrieval_counts,
            "budget_warning_sent": budget_warning_sent,
            "guard_task_id": guard_task_id,
            "narration_actions": narration_actions,
            "narration_revision": narration_revision,
            # 显式复位：checkpoint 会把上轮的挂起标记带回本轮状态，
            # 不复位会让续跑轮的正常工具执行被误判为挂起而提前收口
            "approval_suspended": False,
        }

    def _review_tool_action(
        self,
        state: AgentState,
        tool_call: dict[str, Any],
        tool_policy: ToolPolicy,
    ):
        """B-7 行动审查：后果授权 + 规则引擎 + 对外内容独立审查。

        任何异常都返回 None（调用方继续走确认），绝不因审查故障放行。
        """
        try:
            from app.http.app import injector
            from internal.service.action_review_service import ActionReviewService
            from internal.service.tool_confirmation_service import (
                extract_user_query_from_state,
            )

            state_dict = state if isinstance(state, dict) else {}
            account_id = (
                getattr(self.agent_config, "user_id", None)
                or state_dict.get("user_id")
                or state_dict.get("account_id")
            )
            conversation_id, _turn = self._resolve_tool_session_context(state)
            try:
                user_query = extract_user_query_from_state(state)
            except Exception:
                user_query = ""
            return injector.get(ActionReviewService).review(
                account_id,
                str(tool_call.get("name") or ""),
                dict(tool_call.get("args") or {}),
                conversation_id=conversation_id,
                user_query=user_query,
                tool_policy=tool_policy,
            )
        except Exception:
            logger.warning("行动审查失败，按需确认处理", exc_info=True)
            return None

    @staticmethod
    def _build_confirmation_summary(tool_name: str, tool_input: dict[str, Any]) -> str:
        """生成用户可见的授权摘要，避免把原始 Markdown/JSON 直接铺到卡片上。

        文案以「用户能看懂的动作」为主（工具名属技术细节，仅作括注），
        避免直接抛 execute_code / computer_action 一类内部标识给普通用户。
        """
        if tool_name == "os_workspace_scope":
            path = str((tool_input or {}).get("path") or "").strip()
            reason = str((tool_input or {}).get("reason") or "").strip()
            summary = f"Agent 申请本会话内访问目录：{path}"
            return f"{summary}（原因：{reason}）" if reason else summary
        if tool_name == "account_set_theme":
            theme = str((tool_input or {}).get("theme") or "").strip()
            label = "芭比暗夜（深色）" if theme == "barbie-dark" else "芭比粉（浅色）"
            return f"将把账号主题切换为{label}（换设备登录后仍保持）。"
        if tool_name == "account_update_profile":
            values = tool_input or {}
            changes = []
            if values.get("name"):
                changes.append(f"昵称改为「{values.get('name')}」")
            if values.get("avatar_url"):
                changes.append("更换头像")
            return "将修改账号资料：" + ("、".join(changes) if changes else "无具体变更")
        if tool_name == "account_change_email":
            new_email = str((tool_input or {}).get("new_email") or "").strip()
            return f"将把登录邮箱换绑为 {new_email}（需要新邮箱验证码；账号已设密码时还需当前密码）。"
        if tool_name == "account_change_password":
            return "将修改登录密码；成功后其它设备上的旧会话可能失效，需要用新密码重新登录。"
        action = FunctionCallAgent._describe_tool_action(tool_name)
        return f"需要你授权：{action}（工具：{tool_name}），授权后我会继续执行。"

    # 高风险工具的「用户可读动作」表：用户看到的是要发生什么，而不是内部工具名。
    # 未登记的工具走通用文案，不臆测具体行为。
    # 必须是 ClassVar：本类继承 pydantic BaseModel，裸 dict 类属性会被当成字段。
    _TOOL_ACTION_LABELS: ClassVar[dict[str, str]] = {
        "execute_code": "在隔离环境中运行一段代码",
        "computer_action": "操作你的电脑（鼠标、键盘或应用窗口）",
        "browser_action": "在你的浏览器里自动操作网页",
        "computer_control": "控制你的电脑",
        "browser_automation": "在你的浏览器里自动操作网页",
        "os_workspace_scope": "访问本机指定目录",
        "os_file_task": "整理你电脑上的文件",
        "os_recycle_bin": "操作你电脑的回收站",
        # 按需提权：文案要让用户知道「会弹一次 Windows 授权框」，把未知变已知
        "os_elevated": "以管理员权限执行这一步（Windows 会弹出一次授权窗口，点「是」即可）",
        "purge_recycle_bin_item": "彻底删除回收站条目（不可恢复，并释放云端容量）",
        "os_snapshot": "为你电脑上的文件创建快照（可回滚）",
        "send_email": "发送邮件",
        "send_sms": "发送短信",
        "execute_sql": "在数据库上执行语句",
        "execute_shell": "在你电脑上执行系统命令",
        "deploy_application": "部署应用",
        "delete_resource": "删除资源",
        "modify_billing": "修改计费配置",
        "transfer_funds": "发起资金转账",
        "drop_table": "删除数据库表",
        "format_disk": "格式化磁盘",
        "account_set_theme": "切换界面主题",
        "account_update_profile": "修改账号昵称或头像",
        "account_change_email": "换绑登录邮箱",
        "account_change_password": "修改登录密码",
    }

    @classmethod
    def _describe_tool_action(cls, tool_name: str) -> str:
        """把工具名翻译成用户可读动作；未登记时返回通用描述。"""
        normalized = str(tool_name or "").strip()
        label = cls._TOOL_ACTION_LABELS.get(normalized)
        if label:
            return label
        return "执行一项需要你确认的操作"

    def _build_tool_message_content(self, content: Any, *, budget: dict) -> Any:
        """把工具结果里的截图提升为图片块（视觉闭环，仅当模型支持且有预算）。

        为什么要做：GUI 截图此前只作为文本 URL 进入 ToolMessage，主模型看不到图，
        只能靠文字元素树推断；自绘界面/图标按钮因此只能"猜坐标"。
        提升为 image block 后，模型可以直接看图选号（配合 annotate 的元素编号）。

        安全边界：只接受 http(s)；每轮预算 2 张；模型不支持 IMAGE_INPUT 时只做 URL 脱敏。
        """
        if not isinstance(content, str):
            return content
        features = getattr(getattr(self, "llm", None), "features", None) or []
        supports_image = ModelFeature.IMAGE_INPUT.value in features
        budget_remaining = int(budget.get("remaining") or 0)
        try:
            from internal.core.language_model.entities.model_entity import (
                _normalize_image_url_for_llm,
            )
            from internal.lib.tool_result_images import extract_tool_result_image_urls
        except Exception:
            logger.debug("工具结果图片提取失败，按纯文本处理", exc_info=True)
            return content
        if not supports_image or budget_remaining <= 0:
            # 不支持图片/预算耗尽：文本里的裸媒体 URL 会被上游网关预取，
            # 私有或过期签名 URL 预取失败会造成整轮 400，因此统一脱敏为占位
            try:
                urls = extract_tool_result_image_urls(content, limit=8)
            except Exception:  # noqa: BLE001
                return content
            text_only = content
            for url in urls:
                text_only = text_only.replace(url, "[图片]")
            logger.debug(
                "[tool-image] 无视觉/无预算，脱敏 %s 个 URL（残留 http=%s）",
                len(urls),
                "http" in text_only,
            )
            return text_only
        try:
            urls = extract_tool_result_image_urls(content, limit=budget_remaining)
        except Exception:
            logger.debug("工具结果图片提取失败，按纯文本处理", exc_info=True)
            return content
        if not urls:
            return content
        budget["remaining"] = int(budget["remaining"]) - len(urls)
        image_blocks: list[dict[str, Any]] = []
        text = content
        for url in urls:
            try:
                normalized = _normalize_image_url_for_llm(url)
            except Exception:  # noqa: BLE001 - 单张图异常不影响整轮
                normalized = ""
            if normalized.startswith("data:"):
                image_blocks.append({"type": "image_url", "image_url": {"url": normalized}})
                # 内联后从文本里移除裸 URL：部分网关会预取文本中的所有媒体 URL，
                # 预取失败（私有/过期签名 URL）会让整轮请求 400（media_fetch_failed）
                text = text.replace(url, "[图片]")
            else:
                text = text.replace(url, "[图片暂不可用]")
        if not image_blocks:
            logger.debug(
                "[tool-image] 工具结果未产生图片块：文本残留 http=%s",
                "http" in text,
            )
            return text
        logger.debug("[tool-image] 已提升 %s 个图片块", len(image_blocks))
        return [
            {"type": "text", "text": text},
            *image_blocks,
        ]

    @staticmethod
    def _build_user_visible_tool_result(tool_name: str, serialized_result: str) -> str:
        """工具结果只展示给用户可读摘要，避免把 approval_token/原始命令泄露到思考区。"""
        if tool_name not in {"os_file_task"}:
            return serialized_result
        try:
            result = json.loads(serialized_result)
        except Exception:
            return serialized_result
        if not isinstance(result, dict):
            return serialized_result
        summary = str(result.get("summary", "") or "")
        if not summary:
            return json.dumps(
                {"ok": bool(result.get("ok")), "error": result.get("error", "")},
                ensure_ascii=False,
            )
        return FunctionCallAgent._strip_markdown_artifacts(summary)

    @staticmethod
    def _strip_markdown_artifacts(text: str) -> str:
        """把工具结果里的 Markdown 装饰符去掉，避免用户思考区出现 **/```/- 等噪音。"""
        lines = []
        for raw_line in str(text or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            line = re.sub(r"^#{1,6}\s*", "", line)
            line = re.sub(r"^[-*+]\s+", "", line)
            line = re.sub(r"^\d+\.\s+", "", line)
            line = line.replace("**", "").replace("`", "")
            lines.append(line)
        return "\n".join(lines)

    def _tool_registry_thread_id(self) -> str:
        """返回工具登记表命名空间：稳定 thread_id（checkpoint 维度，跨崩溃稳定）。

        仅当启用了进程级 checkpoint（enable_checkpoint + checkpoint_thread_id）时
        返回 thread_id，否则返回空串（登记表不启用）。
        """
        agent_config = getattr(self, "agent_config", None)
        if agent_config is None:
            return ""
        if not getattr(agent_config, "enable_checkpoint", False):
            return ""
        return (getattr(agent_config, "checkpoint_thread_id", "") or "").strip()

    def _registry_redis_client(self):
        """返回登记表用的 redis client（与队列管理器共享，线程安全）。"""
        manager = getattr(self, "_agent_queue_manager", None)
        if manager is None:
            return None
        return getattr(manager, "redis_client", None)

    def _lookup_registered_tool_result(self, tool_call) -> str | None:
        """查询登记表：tool_call 是否已在崩溃前执行完。

        Returns:
            - 已登记 done：返回登记的结果字符串（调用方应跳过执行直接重放）；
            - 未登记 / 登记 running / 查询失败：返回 None（调用方按正常流程执行）。
        """
        thread_id = self._tool_registry_thread_id()
        if not thread_id:
            return None
        try:
            from internal.core.agent.tool_execution_registry import get_status

            record = get_status(
                self._registry_redis_client(),
                thread_id,
                str(tool_call.get("id", "")),
            )
            if not record:
                return None
            if record.get("status") == "done" and "result" in record:
                return str(record.get("result"))
        except Exception:
            logger.warning("查询工具登记表失败，按未登记处理 tool=%s", tool_call.get("name"), exc_info=True)
        return None

    def _is_crash_interrupted_tool(self, tool_call) -> bool:
        """该 tool_call 是否为崩溃残留（登记 running，即工具已发起但结果未知）。"""
        thread_id = self._tool_registry_thread_id()
        if not thread_id:
            return False
        try:
            from internal.core.agent.tool_execution_registry import get_status

            record = get_status(
                self._registry_redis_client(),
                thread_id,
                str(tool_call.get("id", "")),
            )
            return bool(record and record.get("status") == "running")
        except Exception:
            logger.warning("查询工具崩溃残留状态失败 tool=%s", tool_call.get("name"), exc_info=True)
            return False

    def _handle_browser_handoff(
        self,
        *,
        state: AgentState,
        tool_call: dict[str, Any],
        tool_policy: ToolPolicy,
        public_tool_result: Any,
        account_id,
        tool_call_id: str,
        latency: float,
    ) -> tuple[str, bool]:
        """浏览器人工接管：创建确认卡并阻塞等待用户点「继续」。

        复用既有确认/等待框架（不新建第二套 handoff 状态机）：
        - 确认记录 = pending 的 ToolConfirmation（tool_name=browser_action）；
        - 用户在工作台点「继续」→ ToolConfirmationService.confirm；
        - 本函数返回后，模型收到「先 snapshot」的提示，继续同一任务。

        返回值：``(改写后的工具结果 JSON, 是否已完成)``。
        """
        payload: dict[str, Any] = {}
        if isinstance(public_tool_result, dict):
            payload = public_tool_result
        elif isinstance(public_tool_result, str):
            try:
                parsed = json.loads(public_tool_result)
                if isinstance(parsed, dict):
                    payload = parsed
            except Exception:
                payload = {}
        handoff = payload.get("handoff") if isinstance(payload.get("handoff"), dict) else {}
        message = str(
            handoff.get("message")
            or "页面需要你手动完成操作（验证码/登录）后继续"
        )
        session_id = str(handoff.get("session_id") or payload.get("session_id") or "")
        confirmation = self._create_tool_confirmation(
            state,
            tool_call,
            tool_policy,
            reason=f"浏览器等待人工操作：{message}",
        )
        if confirmation is None:
            # 确认机制不可用：保留原结果，按失败处理
            return (
                json.dumps(payload or {"ok": False}, ensure_ascii=False, default=str),
                False,
            )
        confirmation_id = str(confirmation.get("id") or "")
        self.agent_queue_manager.publish(
            state["task_id"],
            AgentThought(
                id=tool_call_id,
                task_id=state["task_id"],
                event=QueueEvent.TOOL_CONFIRMATION_REQUIRED.value,
                thought="需要你完成页面操作后继续。",
                observation=(
                    f"{message}（确认ID: {confirmation_id}）。"
                    "完成后点「继续」，我会接着操作。"
                ),
                tool=tool_call["name"],
                tool_input=redact_tool_input(
                    tool_call["name"], tool_call.get("args") or {}
                ),
                confirmation_id=confirmation_id,
                confirmation_status="pending",
                execution_summary=message,
                risk_level=str(confirmation.get("risk_level") or "medium"),
                grantable=False,
                latency=latency,
            ),
        )
        # handoff 不允许 30s 挂起宽限：用户可能要在页面里过验证码/登录。
        decision = self._wait_for_confirmation(
            confirmation_id,
            account_id=account_id,
            state=state,
            allow_suspend=False,
        )
        if decision == "confirmed":
            return (
                json.dumps(
                    {
                        "ok": True,
                        "handoff_completed": True,
                        "session_id": session_id,
                        "hint": (
                            "用户已在页面上完成人工操作（验证码/登录等）。"
                            "请先调用 snapshot 查看当前页面，再决定下一步；"
                            "不要重复刚才失败的动作。"
                        ),
                    },
                    ensure_ascii=False,
                ),
                True,
            )
        if decision == "suspend":
            return (
                json.dumps(
                    {
                        "ok": False,
                        "handoff_pending": True,
                        "error": "已挂起等待用户完成页面操作",
                    },
                    ensure_ascii=False,
                ),
                False,
            )
        return (
            json.dumps(
                {
                    "ok": False,
                    "handoff_cancelled": True,
                    "error": "用户未完成页面操作（取消或等待超时）",
                    "session_id": session_id,
                },
                ensure_ascii=False,
            ),
            False,
        )

    def _create_tool_confirmation(
        self,
        state: AgentState,
        tool_call: dict[str, Any],
        tool_policy: ToolPolicy,
        *,
        review_decision: Any = None,
        reason: str | None = None,
    ) -> dict[str, Any] | None:
        try:
            from types import SimpleNamespace

            from internal.extension.database_extension import db
            from internal.service.tool_confirmation_service import (
                ToolConfirmationService,
                build_resume_context,
                extract_user_query_from_state,
            )

            tool_name = tool_call.get("name", "")
            # 风险等级由 ToolPolicy 单点决定：send_email/sms=sensitive；
            # browser_action=medium（只读动作通常不弹卡，click/type/press 才确认）；
            # 其余需确认的工具=high。
            risk_level = tool_policy.risk_level_for(
                tool_name, tool_call.get("args") or {}
            )
            state_dict = state if isinstance(state, dict) else {}
            account_id = (
                getattr(self.agent_config, "user_id", None)
                or state_dict.get("user_id")
                or state_dict.get("account_id")
            )
            # 来源上下文：审批中心/深链需要（迁移新增列 conversation_id/message_id，
            # 此前一直为空 → 审批记录无法关联会话与消息）。message_id 用 task_id
            # （助手链路 task_id 即 message.id），conversation_id 走统一的会话解析。
            conversation_id_text, _turn = self._resolve_tool_session_context(state)
            message_id_value = state_dict.get("task_id")
            from uuid import UUID as _UUID

            def _to_uuid_or_none(value):
                try:
                    return _UUID(str(value)) if value else None
                except (ValueError, TypeError):
                    return None

            # 统一入口：创建审批 + 工作项 + Mandate + 投递 effect，禁止在 Agent 内直接写表。
            confirmation = ToolConfirmationService(db=db).create_confirmation(
                account=SimpleNamespace(id=account_id),
                tool_name=tool_name,
                risk_level=risk_level,
                tool_input=dict(tool_call.get("args", {}) or {}),
                spent_credits=0,
                reason=reason or f"等待你确认：{self._describe_tool_action(tool_name)}",
                conversation_id=_to_uuid_or_none(conversation_id_text),
                message_id=_to_uuid_or_none(message_id_value),
                # 复活轨道上下文（阶段 2）：suspended 由挂起实现置 True，
                # 当前恒 False → 复活分发器惰性，不改变现有等待语义
                resume_context=build_resume_context(
                    thread_id=str(getattr(self.agent_config, "checkpoint_thread_id", "") or ""),
                    user_query=extract_user_query_from_state(state),
                ),
                review_decision=review_decision,
                source="agent",
            )
            # 是否允许对话卡勾选「以后不再询问」：以行动审查的 grantable 为准
            # （资金/凭据/不可逆/管理员强制确认 = False）。
            grantable = bool(getattr(review_decision, "grantable", False))
            return {
                "id": str(confirmation.id),
                "status": str(getattr(confirmation, "status", "pending") or "pending"),
                "risk_level": risk_level,
                "grantable": grantable,
            }
        except Exception:
            logger.exception("创建高风险工具确认记录失败: tool=%s", tool_call.get("name", ""))
            return None

    def _wait_for_confirmation(
        self,
        confirmation_id: str,
        *,
        account_id=None,
        timeout_seconds: float | None = None,
        poll_interval: float | None = None,
        state: AgentState | None = None,
        allow_suspend: bool = True,
    ) -> str:
        """挂起等待用户在确认卡片上选择。

        返回值：pending 不会返回；confirmed=用户已确认，cancelled=用户已取消，
        timeout=等待超时（调用方按安全默认取消并继续），suspend=已登记挂起
        （阶段 2b，仅续跑功能开启时可能出现：调用方结束本轮，绝不自动继续）。

        handoff（浏览器人工接管）传 ``allow_suspend=False``：用户可能要在页面里
        完成验证码/登录，不能让 30s 宽限把本轮提前收口；直接阻塞到确认/超时。
        """
        from internal.extension.database_extension import db
        from internal.model.tool_confirmation import ToolConfirmation

        suspend_enabled = _confirmation_suspend_enabled() and allow_suspend
        effective_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self._CONFIRMATION_WAIT_SECONDS
        )
        if suspend_enabled:
            # 挂起模式：阻塞窗口收窄为短宽限（弹窗后给用户一次就地确认的机会），
            # 宽限内未决 → 登记挂起结束本轮，而不是继续等到 600s 再自动取消
            effective_timeout = min(
                effective_timeout, self._CONFIRMATION_SUSPEND_GRACE_SECONDS
            )
        deadline = time.monotonic() + effective_timeout
        interval = (
            poll_interval
            if poll_interval is not None
            else self._CONFIRMATION_POLL_INTERVAL_SECONDS
        )
        from internal.lib.runtime_context import app_session_scope

        wait_started_at = time.monotonic()
        cancel_token = getattr(self.agent_config, "cancel_token", None)
        while True:
            # 用户点「停止」时不必再等确认卡：把确认记录收口为 cancelled，
            # 让审批中心/其他端同步收起，而不是留下 600s 的 pending 悬挂。
            if cancel_token is not None and cancel_token.is_cancelled():
                self._update_confirmation_summary(
                    confirmation_id,
                    "用户已停止本轮执行，确认已取消",
                    status="cancelled",
                )
                return "cancelled"
            status = "pending"
            try:
                # 轮询用 app_session_scope（退出必归还 session）：本函数在 to_thread
                # 线程里每秒查询，跨线程的 scoped session 若不归还，连接会长期挂在池里
                # （与仓库既有注释同源：「线程退出若不 db.session.remove()，连接会停在
                # idle in transaction 直至连接池耗尽」）。
                with app_session_scope(), db.sync_auto_commit() as session:
                    # 会话配置了 expire_on_commit=False，同一 scoped session 复用时会
                    # 命中旧身份映射；强制过期后再查询，才能读到用户刚提交的确认状态。
                    expire_all = getattr(session, "expire_all", None)
                    if callable(expire_all):
                        expire_all()
                    query = session.query(ToolConfirmation).filter_by(id=confirmation_id)
                    if account_id is not None:
                        query = query.filter_by(owner_account_id=account_id)
                    confirmation = query.one_or_none()
                    if confirmation is not None:
                        status = str(confirmation.status or "pending")
            except Exception:
                logger.warning("等待工具确认时查询记录失败", exc_info=True)

            if status != "pending":
                return status
            redirect_message = _consume_redirect(confirmation_id)
            if redirect_message:
                self._update_confirmation_summary(
                    confirmation_id,
                    "用户发送了执行中纠正，已取消本次工具执行并重新规划",
                    status="cancelled",
                )
                return _build_redirect_decision(redirect_message)
            if time.monotonic() >= deadline:
                if suspend_enabled:
                    return self._suspend_confirmation(
                        confirmation_id,
                        account_id=account_id,
                        state=state,
                    )
                return "timeout"
            # 前 30 秒保持 1s 轮询（用户通常立刻点确认，保证响应及时）；
            # 之后退避到最多 5s——长等待期（上限 600s）把 DB 查询从 600 次降到约 150 次。
            if time.monotonic() - wait_started_at > 30:
                interval = min(interval * 1.5, 5.0)
            time.sleep(interval)

    def _suspend_confirmation(
        self,
        confirmation_id: str,
        *,
        account_id=None,
        state: AgentState | None = None,
    ) -> str:
        """登记挂起并返回调用方应执行的决议。

        末次竞态收口：登记函数会重读状态——若等待窗口耗尽的瞬间用户已确认/取消，
        返回该决议（就地继续），只有确实仍 pending 才返回 ``suspend``。
        登记失败（DB 异常等）回退 ``timeout``（既有安全默认：取消并继续）并记日志。
        """
        from internal.service.tool_confirmation_service import (
            extract_user_query_from_state,
            mark_confirmation_suspended,
        )

        thread_id = str(getattr(self.agent_config, "checkpoint_thread_id", "") or "")
        if not thread_id:
            # 未启用进程级 checkpoint 时，登记会话标识作为复活上下文（弱续跑）
            try:
                conversation_id_text, _turn = self._resolve_tool_session_context(
                    state if isinstance(state, dict) else {}
                )
            except Exception:
                conversation_id_text = ""
            thread_id = f"conv:{conversation_id_text}" if conversation_id_text else ""
        latest = mark_confirmation_suspended(
            confirmation_id,
            thread_id=thread_id,
            user_query=extract_user_query_from_state(state or {}),
            subagent_id=str(getattr(self.agent_config, "subagent_id", "") or ""),
        )
        if latest == "suspended":
            return "suspend"
        if latest in ("confirmed", "cancelled"):
            return latest
        logger.warning(
            "登记审批挂起失败，回退超时安全默认: confirmation=%s", confirmation_id
        )
        return "timeout"

    def _update_confirmation_summary(
        self,
        confirmation_id: str,
        summary: str,
        *,
        status: str = "",
    ) -> None:
        """把执行结果/超时状态写回确认记录，供轮询与审计使用。"""
        try:
            from internal.extension.database_extension import db
            from internal.lib.runtime_context import app_session_scope
            from internal.model.tool_confirmation import ToolConfirmation

            with app_session_scope(), db.sync_auto_commit() as session:
                confirmation = (
                    session.query(ToolConfirmation)
                    .filter_by(id=confirmation_id)
                    .one_or_none()
                )
                if confirmation is None:
                    return
                if summary:
                    confirmation.execution_summary = summary
                if status:
                    confirmation.status = status
        except Exception:
            logger.warning("回写工具确认结果失败: confirmation=%s", confirmation_id, exc_info=True)

    @staticmethod
    def _build_tool_not_found_result(tool_call_name: str, tools_by_name: dict[str, Any]) -> str:
        """把可用工具名回灌给模型，促使其基于真实列表重新选择。"""
        available_tool_names = list(tools_by_name.keys())
        preview_limit = 30
        preview = available_tool_names[:preview_limit]
        suffix = ""
        if len(available_tool_names) > preview_limit:
            suffix = f" 等共 {len(available_tool_names)} 个工具"
        available_text = ", ".join(preview) if preview else "无"
        return (
            f"工具未找到: {tool_call_name}。"
            f"请从当前可用工具列表中重新选择并调用: {available_text}{suffix}。"
        )

    def _resolve_tool(
        self,
        tool_call_name: str,
        tools_by_name: dict[str, Any],
        tools_by_alias: dict[str, Any],
    ) -> Any | None:
        """按精确名、别名顺序解析工具。"""
        tool_policy = getattr(self.agent_config, "tool_policy", None) or ToolPolicy()
        requested_name = tool_policy.resolve_tool_name(tool_call_name)

        candidates = (
            requested_name,
        )
        for candidate in candidates:
            if not candidate:
                continue
            tool = tools_by_name.get(candidate)
            if tool is not None:
                return tool

            tool = tools_by_alias.get(candidate)
            if tool is not None:
                return tool

        return None

    def _resolve_tool_session_context(self, state: AgentState) -> tuple[str, str]:
        """从 Agent 执行上下文解析 platform 会话元数据（session_id, conversation_turn）。

        优先级（从请求局部到进程级配置）：
        1. state 内显式携带的 conversation_id / conversation_turn（后续编排层可直接注入）
        2. agent_config.checkpoint_thread_id：进程级 checkpoint 的稳定线程标识，
           由入口（如 assistant_agent_service）以 ``conv:<conversation_id>`` 形式传入
        3. agent_config.runtime_context：编排层携带的 conversation_id/message_id

        conversation_turn = 平台消息轮次边界，语义对齐“该用户消息发出前”，
        用于 worker 侧 rollback_turn 按轮批量回滚。
        """
        conversation_id = (
            str(state.get("conversation_id") or "")
            or str(getattr(self.agent_config, "conversation_id", "") or "")
            or ""
        )
        conversation_turn = str(state.get("conversation_turn") or "").strip()
        if not conversation_turn:
            conversation_turn = str(
                getattr(self.agent_config, "conversation_turn", "") or ""
            ).strip()
        checkpoint_thread_id = (
            getattr(self.agent_config, "checkpoint_thread_id", "") or ""
        ).strip()
        if not conversation_id and checkpoint_thread_id.startswith("conv:"):
            conversation_id = checkpoint_thread_id[len("conv:") :]
        runtime_context = getattr(self.agent_config, "runtime_context", None) or {}
        if isinstance(runtime_context, dict):
            if not conversation_id:
                conversation_id = str(runtime_context.get("conversation_id") or "")
            if not conversation_turn:
                conversation_turn = str(runtime_context.get("conversation_turn") or "")
        if not conversation_turn:
            message_id = str(
                state.get("message_id") or runtime_context.get("message_id") or ""
            )
            if conversation_id and message_id:
                conversation_turn = f"{conversation_id}:{message_id}"
        return conversation_id, conversation_turn

    def _bind_tool_session_context(self, tool: Any, state: AgentState) -> None:
        """把平台会话上下文绑到工具实例（仅当工具尚未绑定时补齐）。

        与 requester 同机制（LangChain BaseTool 的 pydantic 字段）：
        仅对支持 session_id/conversation_turn 的工具字段赋值，且尊重构建期已绑定值，
        不改写模型产生的 tool_call args。
        """
        if getattr(tool, "conversation_turn", "") not in ("", None):
            return
        try:
            from pydantic import BaseModel as _PydanticBaseModel

            if not isinstance(tool, _PydanticBaseModel):
                return
        except Exception:
            return
        session_id, conversation_turn = self._resolve_tool_session_context(state)
        if not conversation_turn:
            return
        try:
            if getattr(tool, "session_id", "") in ("", None):
                tool.session_id = session_id
            if getattr(tool, "conversation_turn", "") in ("", None):
                tool.conversation_turn = conversation_turn
        except Exception:
            logger.debug(
                "绑定 OS 工具会话上下文失败 tool=%s",
                getattr(tool, "name", ""),
                exc_info=True,
            )

    @staticmethod
    def _cancelled_tool_messages(
        tool_calls: list[dict], reason: str = "用户已停止本轮执行，该工具未执行。"
    ) -> list:
        """为用户停止时未执行的工具补闭合消息，避免悬空 tool_calls。"""
        messages = []
        for tool_call in tool_calls or []:
            messages.append(
                ToolMessage(
                    tool_call_id=str(tool_call.get("id") or ""),
                    content=reason,
                    name=str(tool_call.get("name") or ""),
                )
            )
        return messages

    @staticmethod
    def _carry_forward_tool_counts(
        state: AgentState, tool_calls: list[dict]
    ) -> dict[str, dict[str, int]]:
        """把并行批次的调用补记进循环守卫 / 检索预算的计数器。

        为什么需要：串行主循环每执行一个工具就更新 ``action_counts`` 与
        ``retrieval_counts`` 并写回 state；并行批次（``_run_scheduled_tools``）
        两者都没做，等于「并行触发的工具不计次」。模型只要持续把检索放进
        并行批次，就能绕过「同一动作重复上限 / 检索预算」——审计确认
        ``_evaluate_action_guard`` / ``evaluate_retrieval_budget`` 只出现在串行路径。

        这里只**记账**（让后续轮次的守卫看到真实次数），不改变本轮并发语义。
        计数键与串行路径保持同源（``action_signature``），避免两套口径。
        """
        action_counts = dict(state.get("action_counts") or {})
        retrieval_counts = dict(state.get("retrieval_counts") or {})
        for tool_call in tool_calls or []:
            if not isinstance(tool_call, dict):
                continue
            tool_name = str(tool_call.get("name") or "").strip()
            if not tool_name:
                continue
            args = tool_call.get("args")
            try:
                signature = action_signature(tool_name, args)
                action_counts[signature] = int(action_counts.get(signature, 0)) + 1
            except Exception:
                logger.debug("并行批次动作签名失败 tool=%s", tool_name, exc_info=True)
            try:
                _, retrieval_counts = evaluate_retrieval_budget(
                    retrieval_counts, tool_name
                )
            except Exception:
                logger.debug("并行批次检索预算失败 tool=%s", tool_name, exc_info=True)
        return {"action_counts": action_counts, "retrieval_counts": retrieval_counts}

    @staticmethod
    def _evaluate_action_guard(
        action_counts: dict[str, int],
        blocked_tools: dict[str, str],
        tool_name: str,
        args: Any,
    ) -> tuple[str, int, str]:
        """循环守卫判定（纯函数，便于单测）。

        返回 ``(guard_reason, repeat_count, blocked_reason)``：
        - ``tool_blocked``：该工具已被 agent_directive 停用（如验证码）；
        - ``repeated_action``：同一动作签名重复超过上限；
        - 空串：正常执行。
        """
        signature = action_signature(tool_name, args)
        repeat_count = int(action_counts.get(signature, 0)) + 1
        action_counts[signature] = repeat_count
        blocked_reason = str(blocked_tools.get(tool_name) or "")
        if blocked_reason:
            return "tool_blocked", repeat_count, blocked_reason
        if is_polling_tool_call(tool_name, args):
            return "", repeat_count, ""
        limit = (
            MAX_REPEATED_IDEMPOTENT_ACTIONS
            if is_idempotent_tool_call(tool_name, args)
            else MAX_REPEATED_ACTIONS
        )
        if repeat_count > limit:
            return "repeated_action", repeat_count, ""
        return "", repeat_count, ""

    @staticmethod
    def _invoke_tool_with_retry(
        tool: Any,
        tool_call: dict,
        *,
        cancel_token: Any = None,
        message_id: str = "",
    ) -> Any:
        """执行工具（带重试）并在写操作外层持有进程级资源锁。

        批内调度负责同批冲突分轮；本层锁覆盖 multi-agent 波次里不同 Agent
        同时写同一文件/同一设备的场景。只读调用不加锁。
        """
        from internal.core.agent.resource_locks import resource_scope
        from internal.core.agent.tool_scheduling import resolve_schedule_hint

        name = str(tool_call.get("name") or "")
        args = tool_call.get("args") or {}
        hint = resolve_schedule_hint(tool, name, args)
        with resource_scope(
            "" if hint.read_only else hint.scope_key,
            tool_name=name,
            cancel_token=cancel_token,
        ):
            return FunctionCallAgent._invoke_tool_with_retry_unlocked(
                tool,
                tool_call,
                cancel_token=cancel_token,
                message_id=message_id,
            )

    @staticmethod
    def _invoke_tool_with_retry_unlocked(
        tool: Any,
        tool_call: dict,
        *,
        cancel_token: Any = None,
        message_id: str = "",
    ) -> Any:
        """执行工具，仅对「瞬时错误 + 幂等调用」自动重试。

        设计取舍（参照 ZCode 运行时）：
        - 瞬时错误（网络重置/超时/429/5xx）值得重试，但只限重复执行不会产生副作用的
          调用（读页面/检索/导航）；点击、输入、发布、终端写操作一律不自动重试，
          否则会把一次网络抖动放大成重复副作用。
        - 非幂等调用失败仍作为 tool_result 回灌模型，由模型决定是否重试或换方案。
        """
        name = str(tool_call.get("name") or "")
        args = tool_call.get("args") or {}
        idempotent = FunctionCallAgent._is_idempotent_tool(tool, name, args)
        attempts = 0

        def _cancelled() -> bool:
            return bool(cancel_token is not None and cancel_token.is_cancelled())

        # 工具执行统一入口：超时/取消/线程隔离都在 runtime 内完成；
        # 这里只保留“瞬时错误 + 幂等”的重试语义（对齐 ZCode executor）。
        from internal.core.agent.tool_runtime import (
            ToolCancelledError,
            ToolConcurrencyError,
            ToolTimeoutError,
            invoke_tool,
        )

        while True:
            try:
                result = invoke_tool(
                    tool,
                    args,
                    tool_name=name,
                    message_id=message_id,
                    tool_call_id=str(tool_call.get("id") or ""),
                    cancel_token=cancel_token,
                )
            except (ToolTimeoutError, ToolCancelledError, ToolConcurrencyError):
                # 超时的结果未知、取消是用户意图、并发满时本次未执行：都不自动重试
                raise
            except Exception as exc:
                info = classify_exception(exc, source="tool")
                if (
                    info.retryable
                    and idempotent
                    and attempts < MAX_TOOL_RETRIES
                    and not _cancelled()
                ):
                    attempts += 1
                    logger.warning(
                        "工具瞬时失败，自动重试 %s/%s: tool=%s kind=%s error=%s",
                        attempts,
                        MAX_TOOL_RETRIES,
                        name,
                        info.kind,
                        str(exc)[:200],
                    )
                    sleep_before_retry(
                        attempts,
                        base_ms=TOOL_RETRY_BASE_MS,
                        cap_ms=TOOL_RETRY_CAP_MS,
                        retry_after_ms=info.retry_after_ms,
                    )
                    continue
                raise

            # 硬停止（依赖能力不可用）不是瞬时故障：直接返回，禁止自动重试
            if FunctionCallAgent._extract_hard_stop_answer(result):
                return result

            info = classify_tool_payload(result, tool_name=name)
            if (
                info is not None
                and info.retryable
                and idempotent
                and attempts < MAX_TOOL_RETRIES
                and not _cancelled()
            ):
                attempts += 1
                logger.warning(
                    "工具返回瞬时失败，自动重试 %s/%s: tool=%s kind=%s",
                    attempts,
                    MAX_TOOL_RETRIES,
                    name,
                    info.kind,
                )
                sleep_before_retry(
                    attempts,
                    base_ms=TOOL_RETRY_BASE_MS,
                    cap_ms=TOOL_RETRY_CAP_MS,
                    retry_after_ms=info.retry_after_ms,
                )
                continue
            return result

    @staticmethod
    def _is_idempotent_tool(tool: Any, name: str, args: Any) -> bool:
        """幂等判定：内置白名单 + 工具自身元数据（MCP annotations）。"""
        if is_idempotent_tool_call(name, args):
            return True
        metadata = getattr(tool, "metadata", None)
        if not isinstance(metadata, dict):
            return False
        annotations = metadata.get("annotations")
        if isinstance(annotations, dict):
            # MCP 规范：destructiveHint 优先于 idempotentHint
            if annotations.get("destructiveHint") is True:
                return False
            if annotations.get("readOnlyHint") is True or annotations.get("idempotentHint") is True:
                return True
        return metadata.get("parallel_safe") is True

    def _bind_tool_cancel_token(self, tool: Any, state: AgentState) -> None:
        """把当前轮 CancelToken 绑到支持取消的工具（当前为 browser_action）。

        浏览器动作是阻塞式本机 HTTP 调用，工具本身无法感知 LLM 流的取消令牌；
        browser_action 在独立看门狗线程里轮询该令牌，命中后向 worker 发 cancel
        关闭页面，从而立即打断正在等待的 Playwright 操作。
        """
        token = getattr(self.agent_config, "cancel_token", None)
        if token is None:
            return
        try:
            if hasattr(tool, "cancel_token"):
                tool.cancel_token = token
        except Exception:
            logger.debug(
                "绑定工具取消令牌失败 tool=%s",
                getattr(tool, "name", ""),
                exc_info=True,
            )
            return
        # 按需挂载的 browser_action 可能没有 conversation_id；这里用统一解析补齐，
        # 保证同一会话的多次工具调用命中 worker 的同一个浏览器页面。
        if getattr(tool, "name", "") == "browser_action" and not getattr(
            tool, "session_id", ""
        ):
            try:
                session_id, _turn = self._resolve_tool_session_context(state)
                if session_id:
                    tool.session_id = session_id
            except Exception:
                logger.debug("补齐 browser_action session_id 失败", exc_info=True)

    @staticmethod
    def _normalize_tool_alias(tool_name: str | None) -> str:
        if not tool_name:
            return ""

        normalized = str(tool_name).strip()
        if not normalized:
            return ""

        parts = normalized.split("__", 2)
        if len(parts) == 3:
            return parts[2]
        return normalized.replace("-", "_").replace(" ", "_")

    # ------------------------------------------------------------------
    # 失败换同类（披露式）
    # ------------------------------------------------------------------

    _MAX_ALTERNATIVE_TOOLS: ClassVar[int] = 2
    _ALTERNATIVE_DESC_CHARS: ClassVar[int] = 40
    _CROSS_FAMILY_SIMILARITY_THRESHOLD: ClassVar[float] = 0.25

    def _append_alternative_tool_hint(self, tool_result: str, failed_name: str) -> str:
        """失败结果追加同类工具披露（找不到同类时原样返回）。"""
        alternatives = self._find_alternative_tools(failed_name)
        if not alternatives:
            return tool_result
        rendered = "；".join(
            f"{name}（{desc}）" if desc else name for name, desc in alternatives
        )
        return f"{tool_result}\n可尝试的同类工具（本轮已挂载）：{rendered}"

    def _find_alternative_tools(self, failed_name: str) -> list[tuple[str, str]]:
        """在已挂载工具中找与失败工具同类的替代（族前缀 + 字符 bigram 相似度）。

        为什么限定在**已挂载**工具：它们已过治理/权限校验、可直接调用，替换不引入
        新的授权面；未挂载的同类工具走「按能力申请」（request_more_tools）路径，
        不在本披露范围。族前缀示例：`video_trim`→`video`、`skill__x__y`→`skill__x`、
        `mcp__provider__tool`→`mcp__provider`。
        """
        tools = [
            tool
            for tool in (getattr(self.agent_config, "tools", None) or [])
            if tool is not None
        ]
        if len(tools) <= 1:
            return []

        failed_name = str(failed_name or "")
        failed_family = self._tool_name_family(failed_name)
        failed_tool = next(
            (
                tool
                for tool in tools
                if str(getattr(tool, "name", "") or "") == failed_name
            ),
            None,
        )
        failed_text = self._tool_similarity_text(failed_tool, failed_name)

        scored: list[tuple[float, str, str]] = []
        for tool in tools:
            name = str(getattr(tool, "name", "") or "")
            if (
                not name
                or name == failed_name
                or name.startswith(self._PROMPT_ONLY_SKILL_LOADER_PREFIX)
            ):
                continue
            same_family = bool(failed_family) and self._tool_name_family(name) == failed_family
            similarity = self._char_bigram_similarity(
                failed_text, self._tool_similarity_text(tool, name)
            )
            if not same_family and similarity < self._CROSS_FAMILY_SIMILARITY_THRESHOLD:
                continue
            score = (1.0 if same_family else 0.0) + similarity
            description = str(getattr(tool, "description", "") or "")
            scored.append((score, name, description[: self._ALTERNATIVE_DESC_CHARS]))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [(name, desc) for _, name, desc in scored[: self._MAX_ALTERNATIVE_TOOLS]]

    @staticmethod
    def _tool_name_family(name: str) -> str:
        """工具名的族前缀（命名族相同视为强同类）。"""
        text = str(name or "")
        if "__" in text:
            parts = text.split("__")
            return "__".join(parts[:2]) if len(parts) >= 2 else text
        return text.split("_", 1)[0] if "_" in text else ""

    @staticmethod
    def _tool_similarity_text(tool: Any, fallback_name: str) -> str:
        if tool is None:
            return fallback_name
        name = str(getattr(tool, "name", "") or fallback_name)
        description = str(getattr(tool, "description", "") or "")
        return f"{name} {description}"

    @staticmethod
    def _char_bigram_similarity(left: str, right: str) -> float:
        """字符 bigram Jaccard 相似度（中英混合文本通用的轻量口径）。"""

        def _bigrams(text: str) -> set[str]:
            compact = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "", text or "")
            if len(compact) < 2:
                return {compact} if compact else set()
            return {compact[i : i + 2] for i in range(len(compact) - 1)}

        left_set, right_set = _bigrams(left), _bigrams(right)
        if not left_set or not right_set:
            return 0.0
        return len(left_set & right_set) / len(left_set | right_set)

    @staticmethod
    def _observe_tool_output_injection(*, output: Any, tool_name: str, task_id: str) -> None:
        """工具输出注入观测入口（仅日志；失败静默，不影响工具结果流转）。

        接线说明：``internal/security/tool_call_guard.scan_tool_output_for_injection``
        是唯一实现；主链路在此处收口。升级为「内容标注/拦截」前须先积累误报数据。
        """
        try:
            from internal.security.tool_call_guard import scan_tool_output_for_injection

            severity = scan_tool_output_for_injection(
                output=output, tool_name=tool_name, task_id=task_id
            )
            if severity:
                logger.warning(
                    "工具输出检出疑似提示注入特征: tool=%s severity=%s task_id=%s",
                    tool_name,
                    severity,
                    task_id,
                )
        except Exception:
            logger.debug("工具输出注入观测跳过", exc_info=True)

    @classmethod
    def _is_prompt_only_skill_loader_tool(cls, tool_name: str | None) -> bool:
        return str(tool_name or "").startswith(cls._PROMPT_ONLY_SKILL_LOADER_PREFIX)

    @staticmethod
    def _build_prompt_only_skill_loader_result(tool_result: Any) -> tuple[Any, dict[str, Any] | None]:
        """把 prompt-only 技能全文加载结果拆成公开结果与待注入全文。"""
        if not isinstance(tool_result, dict):
            return tool_result, None

        prompt_text = str(tool_result.get("prompt") or tool_result.get("readme") or "").strip()
        if not prompt_text:
            return tool_result, None

        public_result = {
            "skill_id": str(tool_result.get("skill_id") or "").strip(),
            "source_key": str(tool_result.get("source_key") or "").strip(),
            "name": str(tool_result.get("name") or "").strip(),
            "label": str(tool_result.get("label") or "").strip(),
            "description": str(tool_result.get("description") or "").strip(),
            "category": str(tool_result.get("category") or "").strip(),
            "executor_type": str(tool_result.get("executor_type") or "").strip(),
            "prompt_length": len(prompt_text),
            "lease_id": str(tool_result.get("lease_id") or "").strip(),
            "ephemeral": True,
            "loaded": True,
        }
        pending_skill_prompt = {
            "lease_id": public_result["lease_id"],
            "skill_id": public_result["skill_id"],
            "source_key": public_result["source_key"],
            "name": public_result["name"],
            "label": public_result["label"],
            "description": public_result["description"],
            "category": public_result["category"],
            "executor_type": public_result["executor_type"],
            "prompt": prompt_text,
        }
        return public_result, pending_skill_prompt

    @staticmethod
    def _prompt_only_skill_identity_key(skill_payload: dict[str, Any]) -> str:
        return str(
            skill_payload.get("skill_id")
            or skill_payload.get("source_key")
            or skill_payload.get("lease_id")
            or ""
        ).strip()

    @classmethod
    def _deduplicate_pending_skill_prompts(
        cls,
        pending_skill_prompts: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        if not isinstance(pending_skill_prompts, list):
            return []

        deduplicated: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for prompt_item in pending_skill_prompts:
            if not isinstance(prompt_item, dict):
                continue
            prompt_key = cls._prompt_only_skill_identity_key(prompt_item)
            if not prompt_key or prompt_key in seen_keys:
                continue
            prompt_text = str(prompt_item.get("prompt") or "").strip()
            if not prompt_text:
                continue
            deduplicated.append(prompt_item)
            seen_keys.add(prompt_key)
        return deduplicated

    @classmethod
    def _build_pending_skill_prompt_text(
        cls,
        pending_skill_prompts: list[dict[str, Any]] | None,
    ) -> str:
        """把待注入的 prompt-only 技能全文合并成一段文本（仅当前轮次使用）。"""
        deduplicated = cls._deduplicate_pending_skill_prompts(pending_skill_prompts)
        if not deduplicated:
            return ""

        from internal.service.system_prompt_library_service import SystemPromptLibraryService
        wrapper = SystemPromptLibraryService().get_prompt_or_default(
            "prompt_only_skill_wrapper"
        )
        sections: list[str] = [wrapper, ""]
        for prompt_item in deduplicated:
            title = str(prompt_item.get("label") or prompt_item.get("name") or prompt_item.get("source_key") or "Skill").strip()
            source_key = str(prompt_item.get("source_key") or "").strip()
            prompt_text = str(prompt_item.get("prompt") or "").strip()
            if not prompt_text:
                continue
            header = f"### {title}"
            if source_key:
                header += f" (`{source_key}`)"
            sections.extend([header, prompt_text, ""])

        return "\n".join(sections).strip()

    @classmethod
    def _inject_pending_skill_prompts(
        cls,
        messages: list[Any],
        pending_skill_prompts: list[dict[str, Any]] | None,
    ) -> list[Any]:
        """把技能正文拼到**当前用户消息**里，而不是插入一条 SystemMessage。

        插入 SystemMessage 会让其后整段 history 位移，跨轮前缀无法复用（技能加载后
        又会被回收，等于前缀变化两次）。拼到用户消息末尾既保证正文完整，又只影响
        本轮尾部，不破坏 system + 历史前缀。
        """
        if not isinstance(messages, list):
            return []

        prompt_text = cls._build_pending_skill_prompt_text(pending_skill_prompts)
        if not prompt_text:
            return list(messages)

        injected_messages = list(messages)
        for index in range(len(injected_messages) - 1, -1, -1):
            message = injected_messages[index]
            if isinstance(message, HumanMessage):
                injected_messages[index] = HumanMessage(
                    content=prepend_turn_context(message.content, prompt_text)
                )
                return injected_messages

        # 理论不会发生（每轮至少有一条用户消息）；找不到时不插 SystemMessage，
        # 避免为了注入正文而打断前缀稳定。
        logger.warning("技能正文注入跳过：本轮未找到用户消息")
        return injected_messages

    @classmethod
    def _tools_condition(cls, state: AgentState) -> Literal["tools", "__end__"]:
        """检测下一个节点是执行tools节点，还是直接结束"""
        # 1.提取状态中的最后一条消息(AI消息)
        messages = state["messages"]
        ai_message = messages[-1]

        # 2.检测是否存在tools_calls这个参数，如果存在则执行tools节点，否则结束
        if hasattr(ai_message, "tool_calls") and len(ai_message.tool_calls) > 0:
            return "tools"

        return END

    @classmethod
    def _tools_after_condition(cls, state: AgentState) -> Literal["llm", "__end__"]:
        """工具节点后继条件边（阶段 2b）。

        等待审批窗口耗尽并登记挂起时，``approval_suspended`` 置位——
        本轮到此结束（释放 worker/流），不再回 LLM 继续推理；
        用户确认后由复活轨道以预授权续跑。

        ``hard_stop``：工具明确声明依赖能力不可用（如桌面端离线）。
        必须在图层面收口，不能只靠提示词——实测模型会无视「停止」指令，
        继续调终端/沙箱抓 HTML 绕路，把迭代预算烧完。
        """
        if (
            state.get("approval_suspended")
            or state.get("clarification_pending")
            or state.get("hard_stop")
        ):
            return END

        return "llm"

    @staticmethod
    def _extract_agent_directive(tool_result: Any) -> dict[str, Any]:
        """提取工具声明的作用域指令（如 ``{"stop_tool": "browser_action"}``）。"""
        payload: Any = tool_result
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                return {}
        if not isinstance(payload, dict):
            return {}
        directive = payload.get("agent_directive")
        return directive if isinstance(directive, dict) else {}

    @staticmethod
    def _extract_hard_stop_answer(tool_result: Any) -> str:
        """从工具结果提取 hard_stop 的用户可见结论；非 hard_stop 返回空串。

        工具结果可能是 dict 或 JSON 字符串（工具统一序列化后进 ToolMessage）。
        """
        payload: Any = tool_result
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                # 兜底：部分路径会把 dict 结果 str() 成 Python repr（单引号），
                # 标准 JSON 解析失败但仍是合法字面量。不加这层时 hard_stop
                # 信号会被静默吞掉（实测同批剩余工具继续执行）。
                try:
                    import ast

                    payload = ast.literal_eval(payload)
                except Exception:
                    return ""
        if not isinstance(payload, dict) or not payload.get("hard_stop"):
            return ""
        error = str(payload.get("error") or "").strip()
        # 防止把整段工具报错原样重复一遍：只保留「【停止】」前的可读原因。
        reason = error.split("【停止】", 1)[0].strip() or "依赖的能力当前不可用"
        # 2026-11-15：原文「任务已停止：不会再用终端、沙箱或静态抓取替代执行」是内部策略，
        # 拼进回答后与 reason 重复说同一件事；改成一句人话，保留「停止 + 可恢复」语义。
        return (
            f"{reason}\n\n"
            "这一轮我先停在这里，不会绕开它硬做。你准备好后告诉我继续。"
        )

    @classmethod
    def _preset_operation_condition(cls, state: AgentState) -> Literal["long_term_memory_recall", "__end__"]:
        """预设操作条件边，用于判断是否触发预设响应"""
        # 1.提取状态的最后一条消息
        message = state["messages"][-1]

        # 2.判断消息的类型，如果是AI消息则说明触发了审核机制，直接结束
        if message.type == "ai":
            return END

        return "long_term_memory_recall"

    def _calculate_usage(
        self,
        state: AgentState,
        gathered,
        *,
        messages: list[Any] | None = None,
    ) -> tuple[int, int, int, int, float, float, float, float]:
        """计算输入输出token、缓存命中token以及价格。

        优先使用 LLM 返回的真实 usage（含 provider 上下文缓存命中 cached_tokens，
        命中缓存时按缓存价计费，同模型重试/续跑命中缓存能真实省钱）；
        提取不到真实 usage 时退回 tiktoken 估算（估算无缓存概念，cached=0）。
        """
        input_price, output_price, unit = self.llm.get_pricing()
        cached_token_count = 0
        input_token_count = 0
        output_token_count = 0
        try:
            from internal.core.agent.usage_utils import extract_token_usage_from_stream

            usage = extract_token_usage_from_stream([gathered])
            if usage:
                input_token_count = int(usage.get("prompt_tokens") or 0)
                output_token_count = int(usage.get("completion_tokens") or 0)
                cached_token_count = int(usage.get("cached_tokens") or 0)
        except Exception:
            logger.debug("提取真实 usage 失败，退回 tiktoken 估算", exc_info=True)

        if input_token_count <= 0 and output_token_count <= 0:
            encoding = tiktoken.get_encoding("cl100k_base")
            input_token_count = len(encoding.encode(normalize_usage_text(state["messages"])))
            output_token_count = len(encoding.encode(normalize_usage_text(gathered)))
            cached_token_count = 0
        # 上下文规模可观测：单次调用 prompt 过大是「历史/工具结果重放」的直接信号。
        # 生产日志级别是 WARNING，故这里只在**超过阈值**时告警（不是每次调用都记）。
        # 阈值 50k：正常单轮（系统提示 + 工具清单 + 最近上下文）约 10–25k。
        if input_token_count > 50000:
            prompt_messages = list(messages or [])
            prompt_chars = [len(str(getattr(m, "content", "") or "")) for m in prompt_messages]
            total_chars = sum(prompt_chars)
            largest = max(prompt_chars) if prompt_chars else 0
            logger.warning(
                "单次 LLM 调用上下文偏大：prompt≈%s tokens（%s）；"
                "实际 prompt 消息 %s 条 / %s 字符（最大单条 %s 字符）；"
                "agent state 累计消息 %s 条。若持续出现，检查会话历史与工具结果重放",
                input_token_count,
                "provider 实测" if usage else "tiktoken 估算",
                len(prompt_messages),
                total_chars,
                largest,
                len(state.get("messages") or []),
            )
        total_token_count = input_token_count + output_token_count
        total_price = (
            (input_token_count - cached_token_count) * input_price + output_token_count * output_price
        ) * unit
        return (
            input_token_count,
            output_token_count,
            cached_token_count,
            total_token_count,
            total_price,
            unit,
            input_price,
            output_price,
        )

    def _apply_output_review(self, content: str) -> str:
        """按输出审核规则处理文本"""
        review_config = self.agent_config.review_config
        if review_config["enable"] and review_config["outputs_config"]["enable"]:
            for keyword in review_config["keywords"]:
                content = re.sub(re.escape(keyword), "**", content, flags=re.IGNORECASE)
        return content

    @classmethod
    def _normalize_chunk_content(cls, content) -> str:
        """将chunk content规范化为文本"""
        if isinstance(content, str):
            return content
        return ""
