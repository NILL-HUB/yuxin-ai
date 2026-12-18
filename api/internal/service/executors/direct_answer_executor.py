import json
import logging
import re
import time
import uuid
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.user_progress import (
    ProgressStage,
    ProgressStatus,
    build_memory_progress_thought,
    build_progress_thought,
    build_tool_progress_thought,
    resolve_task_uuid,
)
from internal.core.agent.usage_utils import charge_for_feature, extract_token_usage, normalize_token_usage
from internal.service.language_model_service import (
    LanguageModelService,
    RuntimeFallbackLanguageModelProxy,
)
from internal.service.memory.llm_activity_probe import LLMActivityProbe
from internal.service.system_prompt_library_service import SystemPromptLibraryService

logger = logging.getLogger(__name__)

# 知识库检索工具名（与 tool_policy / retrieval_service 保持一致）
KNOWLEDGE_RETRIEVAL_TOOL_NAMES = {"search_knowledge_base", "dataset_retrieval", "recall_dataset"}


class DirectAnswerExecutor:
    """轻量直接回答执行器，不经 Agent 循环，直接调 LLM。

    同时实现两种调用契约：
    - ``stream``: 面向 SSE 的流式生成（保留向后兼容）
    - ``execute``: 面向 ``ExecutionCoordinatorService`` 的 ``TaskExecutor`` 协议，
      返回 dict 结果，使 direct_answer 模式也能纳入协调器统一编排。

    v2 增强（对应「系统知识库生效 + 硬编码提示词可管理」需求）：
    - 支持注入 ``tools``（知识库检索等），直接回答阶段也能检索系统知识库；
    - system prompt 不再硬编码，改为从系统提示词库（SystemPromptLibraryService）
      读取可管理版本，未配置时回退到内置默认文本。
    """

    # 工具调用最大轮数（首轮可能出工具，随后带工具结果再请求，最多再请求 2 次）
    MAX_TOOL_ROUNDS = 2

    def __init__(self, language_model_service=None, credit_service=None, account_id=None, llm=None, tools=None, system_prompt_override=None, user_memory_text="", user_goals_text="", turn_context_entry_kind="assistant_agent", turn_context_sections=None, image_urls=None, history=None, distant_summary="", attachment_text=""):
        self.language_model_service = language_model_service
        self.credit_service = credit_service
        self.account_id = account_id
        # 外层传入的已解析 LLM 实例（优先使用，避免独立解析到不可用模型）
        self._injected_llm = llm
        # 知识库检索等工具（BaseTool 列表），为空时行为与旧版一致
        self.tools = list(tools or [])
        # 外层传入的系统提示词（首页助手路径会注入系统知识库身份认知内容）
        self.system_prompt_override = system_prompt_override
        # 外层召回的长期记忆文本：拼进用户消息（system 保持稳定前缀）
        self.user_memory_text = str(user_memory_text or "").strip()
        # 活跃用户长期目标（独立 TurnContext section，不混进记忆召回文本/进度行）
        self.user_goals_text = str(user_goals_text or "").strip()
        # 入口类型：TurnContext 按 ConversationProfile.memory_scope 过滤 section
        self.turn_context_entry_kind = str(turn_context_entry_kind or "assistant_agent")
        # 本轮扩展动态来源 section（待办/日程/后台任务/主动动态/工作台）
        self.turn_context_sections = list(turn_context_sections or [])
        # 会话历史（ContextOrchestrator 的 recent_messages）：直答路径同样必须带。
        # 历史缺陷：指挥官把「上一轮你列出的第一个文件是什么」判成 direct_answer，
        # 而这里从未接收历史 → 模型只看当前问题，答「没拿到上一轮内容」（2026-11-14 实测）。
        self.history = self._normalize_history(history)
        # 远期摘要（ContextOrchestrator 的 distant_summary）：长会话压缩后直答也要有。
        self.distant_summary = str(distant_summary or "").strip()
        # 本轮用户图片输入：直答路径同样要把图片带给模型（否则带图提问只剩文字）
        self.image_urls = list(image_urls or [])
        # 非图片附件（音频/视频/文档）经视觉模型"看完"后写成的文字块（2026-12-04）。
        # 为什么传文本而不是原文件：几百页文档/GB 级视频直接塞给主 LLM 会撑爆上下文，
        # 图表与版式信息纯文本也抽不出来；由附件层先转成结构化描述再注入本轮消息。
        self.attachment_text = str(attachment_text or "").strip()
        # 流式调用后填充，供外层做计费和持久化
        self.last_answer = ""
        self.last_token_usage = None
        # 流式期间收集的 AgentThought（推理链等），供外层持久化，避免 reload 时思考内容丢失
        self.collected_thoughts: list[dict] = []
        # 直答路径的结构化澄清：request_clarification 调用后本轮立刻结束，不继续瞎猜。
        self._clarification_requested = False
        self._clarification_question = ""

    @staticmethod
    def _normalize_history(history) -> list:
        """把历史消息归一化为 LangChain 消息列表（单一格式）。

        接受 LangChain 消息列表或 OpenAI dict 列表；两者都在这里收敛，
        后续 ``stream``（转 OpenAI chunks）与 ``execute``（LangChain stream）
        都从同一份归一化结果取，避免两条路径各写一套格式判断。
        """
        if not history:
            return []
        try:
            from langchain_core.messages import BaseMessage, convert_to_messages

            messages = list(history)
            if all(isinstance(message, BaseMessage) for message in messages):
                return messages
            return convert_to_messages(messages)
        except Exception:
            logger.warning("直答历史消息归一化失败，按无历史处理", exc_info=True)
            return []

    def _openai_history(self) -> list[dict]:
        """历史消息转 OpenAI chunks（``stream`` 走原生 client）。"""
        if not self.history:
            return []
        try:
            from langchain_core.messages import convert_to_openai_messages

            return convert_to_openai_messages(self.history)
        except Exception:
            logger.warning("直答历史消息转 OpenAI 格式失败，按无历史处理", exc_info=True)
            return []

    def _resolve_system_prompt(self) -> str:
        """从系统提示词库读取可管理的 direct_answer system prompt，未配置时回退 YAML 内置默认。

        只返回**每轮不变**的内容：时间与用户记忆由 `_build_turn_context` 拼到
        用户消息里，让 system 成为稳定前缀（provider 前缀缓存命中的前提）。
        """
        if self.system_prompt_override:
            return self.system_prompt_override
        try:
            prompt = SystemPromptLibraryService().get_prompt_or_default("direct_answer_system_prompt")
        except Exception:
            logger.debug("读取系统提示词失败，回退 YAML 默认", exc_info=True)
            # YAML 兜底（数据文件，非代码硬编码）
            prompt = SystemPromptLibraryService().load_yaml_prompts().get(
                "direct_answer_system_prompt", ""
            )
        return prompt

    def _system_prompt(self) -> str:
        """system prompt：仅静态内容 + 按需澄清规范；记忆与时间在用户消息里。"""
        system_prompt = self._resolve_system_prompt()
        # 直答路径也挂载了 request_clarification 时才注入澄清规范；其它入口
        # （WebApp/OpenAPI 等）没有该工具，不能提示模型去调用不存在的工具。
        if (
            "request_clarification" not in system_prompt
            and any(getattr(tool, "name", "") == "request_clarification" for tool in self.tools)
        ):
            clarification = SystemPromptLibraryService().get_prompt_or_default(
                "clarification_instruction"
            )
            if clarification:
                system_prompt = f"{system_prompt}\n\n## 主动澄清\n{clarification.strip()}"
        return system_prompt

    def _build_turn_context(self) -> str:
        """本轮动态上下文（远期摘要 + 用户记忆 + 当前时间）：拼在用户消息里而非 system。"""
        from internal.core.agent.turn_context import build_turn_context

        return build_turn_context(
            long_term_memory=self.distant_summary,
            user_memory=self.user_memory_text,
            user_goals=self.user_goals_text,
            entry_kind=self.turn_context_entry_kind,
            extra_sections=self.turn_context_sections,
        )

    def _build_user_content(self, query: str, llm):
        """构造 user 消息内容：带图且模型支持视觉时返回多模态分块，否则返回纯文本。

        复用模型实例的 convert_to_human_message（内建 ModelFeature.IMAGE_INPUT 判定与
        URL 规范化），模型不支持视觉时该函数自然回退为纯文本，不做二次能力判断。

        附件（音频/视频/文档）已由附件层转成文字，这里**拼在用户原话之前**：
        先给「资料」，再给「问题」，模型更容易把两者对上；同时用户原话保持在末尾，
        不破坏既有「用户最后一个问题」的语义。
        """
        # 附件文本放在问题前面；没有附件时行为与改造前完全一致
        composed = f"{self.attachment_text}\n\n{query}" if self.attachment_text else query
        image_urls = [url for url in (self.image_urls or []) if url]
        if not image_urls:
            return composed
        convert = getattr(llm, "convert_to_human_message", None)
        if callable(convert):
            try:
                return convert(composed, image_urls).content
            except Exception:
                logger.warning("图片消息构造失败，回退纯文本", exc_info=True)
        return composed

    def _build_user_message_content(self, query: str, llm):
        """构造本轮用户消息：动态上下文（记忆/时间）在前，用户原始内容在后。"""
        from internal.core.agent.turn_context import prepend_turn_context

        return prepend_turn_context(
            self._build_user_content(query, llm),
            self._build_turn_context(),
        )

    def _build_tool_schemas(self):
        """把 langchain BaseTool 列表转换为 OpenAI 工具 schema；失败项跳过。"""
        schemas = []
        for tool in self.tools:
            try:
                schema = convert_to_openai_tool(tool)
                if schema:
                    schemas.append(schema)
            except Exception:
                logger.debug("工具转 OpenAI schema 失败 name=%s", getattr(tool, "name", ""), exc_info=True)
        return schemas

    def _find_tool(self, tool_name: str):
        for tool in self.tools:
            if getattr(tool, "name", "") == tool_name:
                return tool
        return None

    def _stream_round(self, llm, native_client, model_name, messages, tool_schemas, answer_parts, reasoning_parts, _stream_started_at, message_id, conversation_id):
        """单轮流式请求：yield 推理/答案事件，返回 (tool_calls, final_usage)。

        原生 client 只用于「非代理模型」；只要模型是 RuntimeFallbackLanguageModelProxy，
        就走它的 ``stream_openai_chunks``，让 401/Key 失效/模型下线也能自动转移。
        """
        from internal.service.model_failover_context import (
            inherited_billing_attrs,
            reset_model_failover_context,
            set_model_failover_context,
        )

        tool_calls: list[dict] = []
        final_usage = None

        def _stream_factory():
            if isinstance(llm, RuntimeFallbackLanguageModelProxy):
                return llm.stream_openai_chunks(messages, tools=tool_schemas or None)
            return self._create_stream_request(native_client, model_name, messages, tool_schemas)

        failover_token = set_model_failover_context(
            account_id=self.account_id,
            message_id=message_id,
            conversation_id=conversation_id,
            entrypoint="direct_answer_native",
            **inherited_billing_attrs(),
        )
        try:
            for chunk in LLMActivityProbe.monitor_stream(
                _stream_factory,
                feature_key="direct_answer",
            ):
                if chunk is None:
                    continue
                # include_usage 开启后，末尾 usage chunk 的 choices 为空数组，
                # usage 在 chunk 顶层（OpenAI 协议）,需先于此捕获，避免被空 choices 跳过
                top_usage = getattr(chunk, "usage", None)
                if top_usage is not None:
                    final_usage = top_usage
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is not None:
                    reasoning_content = getattr(delta, "reasoning_content", None) or ""
                    if reasoning_content:
                        reasoning_parts.append(reasoning_content)
                        yield from self._emit_thought(message_id, conversation_id, reasoning_parts, round(time.monotonic() - _stream_started_at, 3))
                    content = getattr(delta, "content", None) or ""
                    if content:
                        answer_parts.append(content)
                        yield f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps({'answer': content, 'id': message_id, 'conversation_id': conversation_id, 'message_id': message_id}, ensure_ascii=False)}\n\n"
                    delta_tool_calls = getattr(delta, "tool_calls", None)
                    if delta_tool_calls:
                        for tc in delta_tool_calls:
                            idx = getattr(tc, "index", 0) or 0
                            while len(tool_calls) <= idx:
                                tool_calls.append({"id": "", "name": "", "arguments": ""})
                            tc_id = getattr(tc, "id", None)
                            if tc_id:
                                tool_calls[idx]["id"] = tc_id
                            fn = getattr(tc, "function", None)
                            if fn is not None:
                                name = getattr(fn, "name", None)
                                if name:
                                    tool_calls[idx]["name"] = name
                                args = getattr(fn, "arguments", None)
                                if args:
                                    tool_calls[idx]["arguments"] += args
                usage = getattr(choices[0], "usage", None)
                if usage:
                    final_usage = usage
        finally:
            reset_model_failover_context(failover_token)
        return tool_calls, final_usage

    @staticmethod
    def _create_stream_request(native_client, model_name, messages, tool_schemas):
        kwargs = {
            "model": model_name,
            "messages": messages,
            "stream": True,
            # 开启 usage 回传：OpenAI 兼容协议（SiliconFlow/opencode 等）在流末尾
            # 附 usage chunk，direct_answer 计费依赖它，缺省则流式无 usage 导致扣费 0
            "stream_options": {"include_usage": True},
        }
        if tool_schemas:
            kwargs["tools"] = tool_schemas
        return native_client.create(**kwargs)

    def _execute_tool_calls(self, tool_calls, message_id, conversation_id):
        """执行工具调用并 yield 事件；返回追加到 messages 的 tool 结果消息列表。"""
        tool_messages = []
        task_uuid = resolve_task_uuid(message_id)
        for call in tool_calls:
            tool_name = call.get("name", "")
            call_id = call.get("id", "") or f"call_{int(time.time() * 1000)}"
            try:
                arguments = json.loads(call.get("arguments", "{}") or "{}")
            except Exception:
                arguments = {}
            tool = self._find_tool(tool_name)
            # 主动澄清：工具只产出结构化提问；本轮立即结束，不继续执行/瞎猜。
            if tool_name == "request_clarification":
                if tool is None:
                    result = "主动澄清工具不可用"
                    user_action = None
                else:
                    try:
                        from internal.core.agent.tool_runtime import invoke_tool

                        result = invoke_tool(
                            tool,
                            arguments,
                            tool_name=tool_name,
                            message_id=str(message_id or ""),
                            tool_call_id=call_id,
                        )
                        result = str(result or "")
                    except Exception as exc:
                        logger.warning("request_clarification 执行失败", exc_info=True)
                        result = f"主动澄清工具执行失败：{exc}"
                        user_action = None
                    else:
                        try:
                            parsed = json.loads(result)
                            user_action = parsed.get("user_action") if isinstance(parsed, dict) else None
                        except Exception:
                            user_action = None
                question = str((user_action or {}).get("question") or "").strip()
                if question:
                    self._clarification_requested = True
                    self._clarification_question = question
                    try:
                        from internal.service.clarification_context_service import (
                            ClarificationContextService,
                        )

                        ClarificationContextService.remember(
                            conversation_id,
                            question,
                            (user_action or {}).get("options")
                            if isinstance(user_action, dict)
                            else [],
                        )
                    except Exception:
                        logger.warning("记录澄清上下文失败（不阻断对话）", exc_info=True)
                    progress_id = uuid.uuid4()
                    thought = build_tool_progress_thought(
                        task_id=task_uuid,
                        event_id=progress_id,
                        tool_name=tool_name,
                        tool=tool,
                        status=ProgressStatus.SUCCESS,
                        user_action=user_action,
                        display={"summary": "等待用户补充信息"},
                    )
                    payload = {
                        "id": str(thought.id),
                        "task_id": str(thought.task_id),
                        "event": QueueEvent.AGENT_PROGRESS.value,
                        "thought": "",
                        "observation": "",
                        "tool": thought.tool or "",
                        "tool_input": thought.tool_input or {},
                        "answer": "",
                        "conversation_id": conversation_id,
                        "message_id": message_id,
                        "latency": 0,
                        "total_token_count": 0,
                    }
                    self._record_thought(payload)
                    yield (
                        f"event: {QueueEvent.AGENT_PROGRESS.value}\n"
                        f"data:{json.dumps(payload, ensure_ascii=False)}\n\n"
                    )
                    return tool_messages
                tool_messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": tool_name,
                    "content": result,
                })
                continue

            # 用户面进度：开始执行（与完成事件同一 id，前端原地更新）
            progress_id = uuid.uuid4()
            yield self._progress_sse(
                task_uuid,
                progress_id,
                tool_name,
                tool,
                ProgressStatus.RUNNING,
                message_id,
                conversation_id,
            )
            invoke_started_at = time.perf_counter()
            failed = False
            if tool is None:
                failed = True
                result = f"工具不存在: {tool_name}"
            else:
                try:
                    from internal.core.agent.tool_runtime import invoke_tool

                    result = invoke_tool(
                        tool,
                        arguments,
                        tool_name=tool_name,
                        message_id=str(message_id or ""),
                        tool_call_id=call_id,
                    )
                    result = str(result or "")
                except Exception as e:
                    logger.warning("工具执行失败 name=%s", tool_name, exc_info=True)
                    failed = True
                    result = f"工具执行失败: {e}"
            # 用户面进度：执行结果
            yield self._progress_sse(
                task_uuid,
                progress_id,
                tool_name,
                tool,
                ProgressStatus.ERROR if failed else ProgressStatus.SUCCESS,
                message_id,
                conversation_id,
                duration_ms=int((time.perf_counter() - invoke_started_at) * 1000),
            )
            tool_messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "name": tool_name,
                "content": result,
            })
            event = (
                QueueEvent.DATASET_RETRIEVAL.value
                if tool_name in KNOWLEDGE_RETRIEVAL_TOOL_NAMES
                else QueueEvent.AGENT_ACTION.value
            )
            thought_payload = {
                "id": str(uuid.uuid4()),
                "event": event,
                "thought": "",
                "observation": result,
                "tool": tool_name,
                "tool_input": arguments,
                "answer": "",
                "conversation_id": conversation_id,
                "message_id": message_id,
                "latency": 0,
                "total_token_count": 0,
            }
            yield f"event: {event}\ndata:{json.dumps(thought_payload, ensure_ascii=False)}\n\n"
            self._record_thought(thought_payload)
        return tool_messages

    def _progress_sse(
        self,
        task_uuid,
        progress_id,
        tool_name: str,
        tool,
        status: ProgressStatus,
        message_id: str,
        conversation_id: str,
        duration_ms: int = 0,
    ) -> str:
        """用户面工具进度：构造 → 落库集合 → SSE 字符串（direct_answer 路径内部格式）。"""
        thought = build_progress_thought(
            task_id=task_uuid,
            event_id=progress_id,
            stage=ProgressStage.TOOL,
            status=status,
            tool_name=tool_name,
            tool=tool,
            reason="error" if status == ProgressStatus.ERROR else "",
            duration_ms=duration_ms,
        )
        payload = {
            "id": str(thought.id),
            "task_id": str(thought.task_id),
            "event": QueueEvent.AGENT_PROGRESS.value,
            "thought": "",
            "observation": "",
            "tool": thought.tool or "",
            "tool_input": thought.tool_input or {},
            "answer": "",
            "conversation_id": conversation_id,
            "message_id": message_id,
            "latency": 0,
            "total_token_count": 0,
        }
        self._record_thought(payload)
        return (
            f"event: {QueueEvent.AGENT_PROGRESS.value}\n"
            f"data:{json.dumps(payload, ensure_ascii=False)}\n\n"
        )

    def _memory_progress_sse(self, message_id: str, conversation_id: str) -> str:
        """直答路径的记忆叙述：把真实偏好摘要带进用户面（无召回时不发空卡）。"""
        if not str(self.user_memory_text or "").strip():
            return ""
        thought = build_memory_progress_thought(
            task_id=resolve_task_uuid(message_id),
            memory_text=self.user_memory_text,
        )
        # None = 有注入文本但抽不出可展示条目 → 同样不发空卡
        if thought is None:
            return ""
        payload = {
            "id": str(thought.id),
            "task_id": str(thought.task_id),
            "event": QueueEvent.AGENT_PROGRESS.value,
            "thought": "",
            "observation": "",
            "tool": "",
            "tool_input": thought.tool_input or {},
            "answer": "",
            "conversation_id": conversation_id,
            "message_id": message_id,
            "latency": 0,
            "total_token_count": 0,
        }
        self._record_thought(payload)
        return (
            f"event: {QueueEvent.AGENT_PROGRESS.value}\n"
            f"data:{json.dumps(payload, ensure_ascii=False)}\n\n"
        )

    def _record_thought(self, payload: dict) -> None:
        for idx, item in enumerate(self.collected_thoughts):
            if str(item.get("id", "")) == str(payload["id"]) and item.get("event") == payload.get("event"):
                self.collected_thoughts[idx] = payload
                return
        self.collected_thoughts.append(payload)

    # 直答路径的模型偶尔仍选择“用文字提问”而不是调用工具；命中这些明确信号时，
    # 在答案后补一张结构化澄清卡（自由输入），保证用户始终有统一的提问入口。
    _CLARIFY_MARKERS = (
        "请补充",
        "还需要",
        "请提供",
        "请上传",
        "请告诉",
        "哪一份",
        "哪一个",
        "哪个",
        "什么渠道",
        "收件方式",
        "收件人",
        "邮箱地址",
        "发给谁",
        "需要你确认",
    )

    def _looks_like_clarification(self, answer: str) -> bool:
        text = str(answer or "").strip()
        if not text or len(text) > 600:
            return False
        # 模型常用「1）2）3）」列问题而不带问号；有编号列表也视为提问。
        has_question_punct = "？" in text or "?" in text
        has_numbered_question = bool(re.search(r"(?:^|[\s：:])[1-9][）).、]", text))
        if not has_question_punct and not has_numbered_question:
            return False
        return any(marker in text for marker in self._CLARIFY_MARKERS)

    def _post_clarification_sse(self, answer: str, message_id: str, conversation_id: str) -> str:
        if self._clarification_requested:
            return ""
        if not any(getattr(tool, "name", "") == "request_clarification" for tool in self.tools):
            return ""
        if not self._looks_like_clarification(answer):
            return ""
        thought = build_tool_progress_thought(
            task_id=resolve_task_uuid(message_id),
            event_id=uuid.uuid4(),
            tool_name="request_clarification",
            tool=None,
            status=ProgressStatus.SUCCESS,
            user_action={
                "type": "clarify",
                "question": str(answer).strip(),
                "options": [],
                "allow_free_text": True,
            },
            display={"summary": "等待用户补充信息"},
        )
        payload = {
            "id": str(thought.id),
            "task_id": str(thought.task_id),
            "event": QueueEvent.AGENT_PROGRESS.value,
            "thought": "",
            "observation": "",
            "tool": "",
            "tool_input": thought.tool_input or {},
            "answer": "",
            "conversation_id": conversation_id,
            "message_id": message_id,
            "latency": 0,
            "total_token_count": 0,
        }
        self._record_thought(payload)
        return (
            f"event: {QueueEvent.AGENT_PROGRESS.value}\n"
            f"data:{json.dumps(payload, ensure_ascii=False)}\n\n"
        )

    def stream(self, query, conversation_id="", message_id=""):
        """真流式生成：逐 token yield AGENT_MESSAGE 事件 + 推理过程流式显示。

        使用 ChatOpenAI 底层原生 client 直接流式调用（绕过 langchain 的
        _convert_delta_to_message_chunk 转换，该转换会丢弃 reasoning_content 字段），
        从而：
        1. 推理过程（delta.reasoning_content）从 LLM 开始思考时即逐 chunk yield
           为 agent_thought SSE 事件，前端思考框实时滚动显示推理内容；
        2. 答案（delta.content）逐 chunk yield 为 agent_message SSE 事件。

        探针在 60s 无 chunk 产出时终止调用，防止死机。

        注意：本方法只负责 token 流（AGENT_THOUGHT/AGENT_MESSAGE）和错误（ERROR），
        计费、AGENT_END 等事件由外层 _stream_direct_answer 统一管理，
        避免重复事件。完整 answer 和 token_usage 通过实例属性 last_answer/
        last_token_usage 传递给外层。
        """
        answer_parts: list[str] = []
        reasoning_parts: list[str] = []
        final_usage = None
        _stream_started_at = time.monotonic()
        memory_sse = self._memory_progress_sse(message_id, conversation_id)
        if memory_sse:
            yield memory_sse
        try:
            llm = self._resolve_llm()

            # 为支持推理的模型启用 reasoning 模式（reasoning_effort 参数）
            reasoning_llm = self._enable_reasoning(llm)

            # 取底层原生 client（openai.Completions），直接流式调用，
            # 保证 delta.reasoning_content 推理字段不被 langchain 转换层丢弃
            native_client = getattr(reasoning_llm, "client", None) or getattr(reasoning_llm, "openai_client", None)
            model_name = getattr(reasoning_llm, "model_name", None) or getattr(reasoning_llm, "model", None) or ""

            # system prompt 从系统提示词库读取（可管理），未配置时回退内置默认；
            # 并拼接召回的长期记忆，与 single_agent/multi_agent 路径一致
            system_prompt = self._system_prompt()
            messages = (
                [{"role": "system", "content": system_prompt}]
                + self._openai_history()
                + [{"role": "user", "content": self._build_user_message_content(query, reasoning_llm)}]
            )
            tool_schemas = self._build_tool_schemas()

            # 工具调用循环：首轮可出工具（知识库检索等），执行后带结果再请求，
            # 最多 MAX_TOOL_ROUNDS 轮工具执行，随后回合强制只出最终答案
            for round_index in range(self.MAX_TOOL_ROUNDS + 1):
                # microcompact：只改本次请求投影，保留完整 messages 供后续工具/落库。
                request_messages = messages
                try:
                    from internal.core.context_compression import (
                        is_enabled,
                        maybe_clear_old_tool_results_dict,
                    )
                    from internal.core.context_compression.config import (
                        get_microcompact_keep_recent_groups,
                        get_microcompact_min_token_savings,
                    )

                    if is_enabled():
                        request_messages = maybe_clear_old_tool_results_dict(
                            messages,
                            keep_recent_groups=get_microcompact_keep_recent_groups(),
                            min_token_savings=get_microcompact_min_token_savings(),
                        )
                except Exception:
                    request_messages = messages
                if native_client is not None:
                    tool_calls, round_usage = yield from self._stream_round(
                        reasoning_llm, native_client, model_name, request_messages, tool_schemas,
                        answer_parts, reasoning_parts, _stream_started_at,
                        message_id, conversation_id,
                    )
                else:
                    # 无原生 client 时回退 langchain stream（无法获得推理过程）
                    tool_calls, round_usage = yield from self._stream_round_langchain(
                        reasoning_llm, request_messages, tool_schemas,
                        answer_parts, reasoning_parts, _stream_started_at,
                        message_id, conversation_id,
                    )
                if round_usage:
                    final_usage = round_usage
                # 过滤掉无名称的残缺 tool_call；最后一轮不再执行工具
                executable_calls = [
                    c for c in tool_calls
                    if c.get("name") and (c.get("arguments") or c.get("id"))
                ]
                if not executable_calls or round_index >= self.MAX_TOOL_ROUNDS:
                    break
                # 执行工具：yield 事件，并把工具结果消息追加进对话
                for call in executable_calls:
                    if not call.get("id"):
                        call["id"] = f"call_{int(time.time() * 1000)}_{call.get('name', 'tool')}"
                messages.append({
                    "role": "assistant",
                    "content": "".join(answer_parts) or None,
                    "tool_calls": [
                        {
                            "id": call["id"],
                            "type": "function",
                            "function": {
                                "name": call.get("name", ""),
                                "arguments": call.get("arguments", "{}") or "{}",
                            },
                        }
                        for call in executable_calls
                    ],
                })
                tool_messages = yield from self._execute_tool_calls(
                    executable_calls, message_id, conversation_id,
                )
                if self._clarification_requested:
                    break
                try:
                    from internal.core.context_compression import compress_dict_messages

                    tool_messages = compress_dict_messages(tool_messages, protect_recent=0)
                except Exception:
                    logger.warning("context compression skipped for direct answer tool messages", exc_info=True)
                messages.extend(tool_messages)

            # 结构化澄清：本轮以问题收口；问题写入 answer，保证下一轮 LLM 能看到
            # 自己刚才问了什么（历史上下文），卡片负责展示可点选项。
            if self._clarification_requested:
                self.last_answer = self._clarification_question
                if isinstance(final_usage, dict):
                    self.last_token_usage = normalize_token_usage(final_usage)
                else:
                    self.last_token_usage = extract_token_usage(final_usage)
                return

            # 流结束后填充实例属性，供外层计费和持久化
            if final_usage is not None:
                self.last_answer = "".join(answer_parts)
                if isinstance(final_usage, dict):
                    # 原生路径：usage 记录在最后一个 chunk 的 usage 字段
                    self.last_token_usage = normalize_token_usage(final_usage)
                else:
                    # langchain 回退路径：chunk 对象中提取 token_usage
                    self.last_token_usage = extract_token_usage(final_usage)
            else:
                self.last_answer = "".join(answer_parts)
                self.last_token_usage = None

            post_clarification = self._post_clarification_sse(
                self.last_answer, message_id, conversation_id
            )
            if post_clarification:
                yield post_clarification
        except Exception as e:
            logger.exception("DirectAnswerExecutor 流式生成失败")
            # 异常时也填充已收集的部分 answer，避免外层持久化空值
            self.last_answer = "".join(answer_parts)
            self.last_token_usage = None
            yield f"event: {QueueEvent.ERROR.value}\ndata:{json.dumps({'observation': str(e), 'id': message_id, 'conversation_id': conversation_id, 'message_id': message_id}, ensure_ascii=False)}\n\n"

    def _stream_round_langchain(self, llm, messages, tool_schemas, answer_parts, reasoning_parts, _stream_started_at, message_id, conversation_id):
        """langchain 回退路径的单轮流式（无原生 client 时使用，无法获得推理过程）。"""
        tool_calls: list[dict] = []
        final_chunk = None
        langchain_messages = [
            SystemMessage(content=str(messages[0]["content"]))
        ] + [
            HumanMessage(content=msg["content"]) if msg.get("role") == "user" else SystemMessage(content=msg["content"])
            for msg in messages[1:]
            if msg.get("role") in ("user", "system")
        ]
        try:
            for chunk in LLMActivityProbe.monitor_stream(
                lambda: llm.stream(langchain_messages), feature_key="direct_answer"
            ):
                if chunk is None:
                    continue
                final_chunk = chunk if final_chunk is None else final_chunk + chunk
                content = getattr(chunk, "content", "") or ""
                if content:
                    answer_parts.append(content)
                    yield f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps({'answer': content, 'id': message_id, 'conversation_id': conversation_id, 'message_id': message_id}, ensure_ascii=False)}\n\n"
        except Exception:
            logger.debug("langchain 回退流式失败", exc_info=True)
        return tool_calls, final_chunk

    def _emit_thought(self, message_id, conversation_id, reasoning_parts, latency=0):
        """推理过程流式发送到思考框（agent_thought 事件，固定 id 更新同一思考框）。"""
        thought_text = "".join(reasoning_parts)
        yield f"event: {QueueEvent.AGENT_THOUGHT.value}\ndata:{json.dumps({'id': message_id, 'event': QueueEvent.AGENT_THOUGHT.value, 'thought': thought_text, 'observation': '', 'tool': 'reasoning', 'tool_input': {}, 'answer': '', 'conversation_id': conversation_id, 'message_id': message_id, 'latency': latency, 'total_token_count': 0}, ensure_ascii=False)}\n\n"
        # 记录到 collected_thoughts（按 id upsert，仅保留最新完整推理链），
        # 供外层持久化到 DB（reload 时思考内容不丢失），避免每次流式 chunk
        # append 一条导致 DB 中出现大量重复 thought 记录
        for idx, item in enumerate(self.collected_thoughts):
            if str(item.get("id", "")) == str(message_id) and item.get("event") == QueueEvent.AGENT_THOUGHT.value:
                self.collected_thoughts[idx]["thought"] = thought_text
                self.collected_thoughts[idx]["latency"] = latency
                return
        self.collected_thoughts.append({
            "id": message_id,
            "event": QueueEvent.AGENT_THOUGHT.value,
            "thought": thought_text,
            "observation": "",
            "tool": "reasoning",
            "tool_input": {},
            "answer": "",
            "latency": latency,
            "total_token_count": 0,
        })

    def execute(self, item) -> dict:
        """``TaskExecutor`` 协议实现：供 ``ExecutionCoordinatorService`` 编排调用。

        以单次 LLM 调用完成任务，将回答与 token 用量写入结果字典，
        由协调器的 ``_execute_item`` 包装为 ``OrchestratedAgentResult``。

        使用 llm.stream() 真正流式调用，避免长时间无反馈。
        """
        try:
            query = getattr(item, "description", "") or ""
            llm = self._resolve_llm()

            messages = (
                [SystemMessage(content=self._system_prompt())]
                + list(self.history)
                + [HumanMessage(content=self._build_user_message_content(query, llm))]
            )
            # 使用流式调用，收集完整 answer 和 token 用量
            answer_parts = []
            final_chunk = None
            for chunk in llm.stream(messages):
                if chunk is None:
                    continue
                final_chunk = chunk if final_chunk is None else final_chunk + chunk
                content = getattr(chunk, "content", "")
                if content:
                    answer_parts.append(content)

            answer = "".join(answer_parts) if answer_parts else (
                final_chunk.content if final_chunk and hasattr(final_chunk, "content") else ""
            )
            token_usage = extract_token_usage(final_chunk) if final_chunk else None

            # 公共 AI 功能计费（非消息上下文）
            if token_usage and self.account_id is not None:
                charge_for_feature(
                    self.credit_service,
                    self.account_id,
                    "direct_answer",
                    token_usage["total_tokens"],
                )

            return {
                "agent_id": getattr(item, "task_id", ""),
                "task_id": getattr(item, "task_id", ""),
                "answer": answer,
                "confidence": 1.0,
                "sources": [],
                "tool_calls": [],
                "warnings": [],
                "errors": [],
                "cost": {"token_usage": token_usage} if token_usage else {},
                "metadata": {
                    "title": getattr(item, "title", ""),
                    "token_usage": token_usage,
                },
            }
        except Exception as e:
            logger.exception("DirectAnswerExecutor.execute 失败")
            return {
                "agent_id": "",
                "task_id": getattr(item, "task_id", ""),
                "answer": "",
                "errors": ["direct_answer_failed"],
                "warnings": [],
                "confidence": 0,
                "metadata": {"error": str(e)},
            }

    def _resolve_llm(self):
        # 优先使用外层注入的 LLM 实例（与主路径一致的 tier=3 模型）
        # 避免独立解析 get_feature_model() 时走到不可用的模型链路
        if self._injected_llm is not None:
            return self._injected_llm
        return LanguageModelService.get_feature_model("direct_answer")

    @staticmethod
    def _enable_reasoning(llm):
        """为支持推理的模型启用深度推理模式。

        DeepSeek-V4-Flash 通过 SiliconFlow API 的 reasoning_effort 参数启用推理模式：
        - reasoning_effort="high"：标准推理模式（默认推荐）
        - reasoning_effort="max"：最大推理模式（适合复杂 Agent 任务）

        启用后，API 返回的流式 chunk 中 delta.reasoning_content 字段包含推理过程，
        langchain_openai.ChatOpenAI 会将其映射到 chunk.additional_kwargs.reasoning_content。

        仅对支持 reasoning_effort 的模型生效（通过 model_fields 检测），
        不支持的模型直接返回原实例，不影响正常调用。
        """
        try:
            model_fields = getattr(llm.__class__, "model_fields", {}) or {}
            if "reasoning_effort" not in model_fields:
                return llm
            # 已设置 reasoning_effort 的模型不重复设置
            current = getattr(llm, "reasoning_effort", None)
            if current:
                return llm
            # 绑定 reasoning_effort 参数
            bound = llm.bind(reasoning_effort="high")
            return bound
        except Exception:
            logger.debug("启用 reasoning 模式失败，回退到普通模式", exc_info=True)
            return llm
