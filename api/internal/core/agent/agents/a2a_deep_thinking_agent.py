"""A2ADeepThinkingAgent - 保留 A2A 输出语义的深度思考智能体。"""
import json
import logging
import time
import uuid

from langchain_core.messages import AIMessage, messages_to_dict

from internal.core.agent.entities.agent_entity import AgentState, get_max_iteration_response
from internal.core.agent.cancelable_stream import iterate_cancelable
from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.core.language_model.entities.model_entity import ModelFeature
from internal.core.language_model.entities.model_entity import prune_message_images

from .deep_thinking_agent import DeepThinkingAgent

logger = logging.getLogger(__name__)


class A2ADeepThinkingAgent(DeepThinkingAgent):
    """面向 A2A 场景的深度思考智能体。

    复用 DeepThinkingAgent 的 deep_route / sandbox / timeline / artifact 能力，
    仅将最终 LLM 输出节点替换为 A2A 的缓冲发布语义，避免工具调用前的过渡话术
    直接暴露给用户。
    """

    name: str = "a2a_deep_thinking_agent"

    async def _llm_node(self, state: AgentState) -> AgentState:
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
            return {"messages": [AIMessage(max_iteration_response)]}

        event_id = uuid.uuid4()
        start_at = time.perf_counter()
        llm = self.llm
        if (
            ModelFeature.TOOL_CALL.value in (getattr(llm, "features", None) or [])
            and hasattr(llm, "bind_tools")
            and callable(getattr(llm, "bind_tools"))
            and len(self.agent_config.tools) > 0
        ):
            llm = llm.bind_tools(self.agent_config.tools)

        gathered = None
        saw_tool_calls = False
        buffered_text_chunks: list[str] = []
        # 运行时停止令牌：逐 chunk 检查，命中后结束本轮生成并下发已缓冲片段
        cancel_token = getattr(self.agent_config, "cancel_token", None)
        if cancel_token is not None and cancel_token.is_cancelled():
            logger.info(
                "A2A 深度思考 LLM 节点调用前已收到停止请求: task_id=%s",
                state["task_id"],
            )
            return {
                "messages": [AIMessage(content="")],
                "iteration_count": state["iteration_count"] + 1,
            }
        cancelled = False
        try:
            async for chunk in iterate_cancelable(
                llm.astream(prune_message_images(state["messages"])), cancel_token
            ):
                if chunk is None:
                    continue
                if gathered is None:
                    gathered = chunk
                else:
                    gathered += chunk
                    if gathered is None:
                        gathered = chunk

                if getattr(chunk, "tool_calls", None):
                    saw_tool_calls = True

                content = self._normalize_chunk_content(getattr(chunk, "content", ""))
                if content:
                    buffered_text_chunks.append(self._apply_output_review(content))
        except Exception as e:
            logging.exception("A2A 深度思考 LLM 节点发生错误: %s", e)
            self.agent_queue_manager.publish_failure(
                state["task_id"],
                e,
                context="LLM节点发生错误",
            )
            raise

        cancelled = cancelled or (
            cancel_token is not None and cancel_token.is_cancelled()
        )

        if cancelled:
            # 用户已点击「停止」：本 Agent 是缓冲发布语义，把已生成片段以
            # 单条 AGENT_MESSAGE 下发后结束（不再进入工具轮/收尾）。
            partial = "".join(buffered_text_chunks)
            if partial:
                self.agent_queue_manager.publish(
                    state["task_id"],
                    AgentThought(
                        id=event_id,
                        task_id=state["task_id"],
                        event=QueueEvent.AGENT_MESSAGE.value,
                        thought="",
                        message=messages_to_dict(state["messages"]),
                        answer=partial,
                        latency=(time.perf_counter() - start_at),
                    ),
                )
            logger.info(
                "A2A 深度思考 LLM 节点已按停止请求中断: task_id=%s 片段长度=%d",
                state["task_id"],
                len(partial),
            )
            return {
                "messages": [AIMessage(content=partial)],
                "iteration_count": state["iteration_count"] + 1,
            }

        if gathered is None:
            return {
                "messages": [AIMessage(content="")],
                "iteration_count": state["iteration_count"] + 1,
            }

        (
            input_token_count,
            output_token_count,
            cached_token_count,
            total_token_count,
            total_price,
            unit,
            input_price,
            output_price,
        ) = self._calculate_usage(state, gathered)
        final_tool_calls = getattr(gathered, "tool_calls", []) or []
        if saw_tool_calls or final_tool_calls:
            self.agent_queue_manager.publish(
                state["task_id"],
                AgentThought(
                    id=event_id,
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_THOUGHT.value,
                    thought=json.dumps(final_tool_calls, ensure_ascii=False, default=str),
                    message=messages_to_dict(state["messages"]),
                    message_token_count=input_token_count,
                    cached_token_count=cached_token_count,
                    message_unit_price=input_price,
                    message_price_unit=unit,
                    answer="",
                    answer_token_count=output_token_count,
                    answer_unit_price=output_price,
                    answer_price_unit=unit,
                    total_token_count=total_token_count,
                    total_price=total_price,
                    latency=(time.perf_counter() - start_at),
                ),
            )
            return {
                "messages": [gathered],
                "iteration_count": state["iteration_count"] + 1,
            }

        for chunk_content in buffered_text_chunks:
            self.agent_queue_manager.publish(
                state["task_id"],
                AgentThought(
                    id=event_id,
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_MESSAGE.value,
                    thought=chunk_content,
                    message=messages_to_dict(state["messages"]),
                    answer=chunk_content,
                    latency=(time.perf_counter() - start_at),
                ),
            )

        if buffered_text_chunks:
            self.agent_queue_manager.publish(
                state["task_id"],
                AgentThought(
                    id=event_id,
                    task_id=state["task_id"],
                    event=QueueEvent.AGENT_MESSAGE.value,
                    thought="",
                    message=messages_to_dict(state["messages"]),
                    message_token_count=input_token_count,
                    cached_token_count=cached_token_count,
                    message_unit_price=input_price,
                    message_price_unit=unit,
                    answer="",
                    answer_token_count=output_token_count,
                    answer_unit_price=output_price,
                    answer_price_unit=unit,
                    total_token_count=total_token_count,
                    total_price=total_price,
                    latency=(time.perf_counter() - start_at),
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

        return {"messages": [gathered], "iteration_count": state["iteration_count"] + 1}
