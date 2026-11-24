import json
import logging
from dataclasses import dataclass
from typing import Generator

from internal.service.tool_policy_resolver import resolve_tool_policy
from internal.context import current_app, has_app_context
from injector import inject

from internal.core.agent.agents import FunctionCallAgent, ReACTAgent
from internal.core.agent.entities.agent_entity import (
    AgentConfig,
    resolve_agent_max_iterations,
)
from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.context import ContextOrchestrator
from internal.entity.app_entity import AppStatus, DEFAULT_APP_CONFIG
from internal.entity.conversation_entity import InvokeFrom, MessageStatus
from internal.entity.execution_target_entity import ExecutionTarget
from internal.exception import NotFoundException, ForbiddenException
from internal.lib.helper import build_input_parts, build_output_payload
from internal.model import Account, EndUser, Conversation, Message
from internal.schema.openapi_schema import OpenAPIChatReq
from pkg.response import Response
from pkg.sqlalchemy import SQLAlchemy
from .app_config_service import AppConfigService
from .app_config_service import call_config_loader
from .app_runtime_service import AppRuntimeService
from .app_service import AppService
from .base_service import BaseService
from .conversation_service import ConversationService
from .language_model_service import LanguageModelService
from .orchestrator_service import OrchestratorService
from .retrieval_service import RetrievalService
from .skill_service import SkillService
from ..core.language_model.entities.model_entity import ModelFeature


logger = logging.getLogger(__name__)


@inject
@dataclass
class OpenAPIService(BaseService):
    """开放API服务"""
    db: SQLAlchemy
    app_service: AppService
    app_runtime_service: AppRuntimeService
    retrieval_service: RetrievalService
    app_config_service: AppConfigService
    conversation_service: ConversationService
    language_model_service: LanguageModelService
    skill_service: SkillService | None = None
    orchestrator_service: OrchestratorService | None = None

    @staticmethod
    def _extract_builtin_tools_from_tool_subset(
        tool_subset: dict,
        *,
        existing_tools: list[dict],
        max_extra: int = 3,
    ) -> list[dict]:
        """从 orchestrator 的 tool_subset 中提取 builtin 工具，转换为运行时 tools_config 格式。"""
        selected = tool_subset.get("selected_tools") or []
        if not selected:
            return []
        existing_keys: set[tuple[str, str]] = set()
        for t in existing_tools:
            if not isinstance(t, dict):
                continue
            if t.get("type") != "builtin_tool":
                continue
            prov = t.get("provider_id") or (t.get("provider") or {}).get("id")
            name = t.get("tool_id") or (t.get("tool") or {}).get("name")
            if prov and name:
                existing_keys.add((prov, name))

        result: list[dict] = []
        seen_keys: set[tuple[str, str]] = set()
        for cand in selected:
            if not isinstance(cand, dict):
                continue
            if cand.get("source_type") != "builtin":
                continue
            if len(result) >= max_extra:
                break
            provider_id = cand.get("provider_id", "")
            tool_name = cand.get("name", "")
            if not provider_id or not tool_name:
                continue
            key = (provider_id, tool_name)
            if key in existing_keys or key in seen_keys:
                continue
            seen_keys.add(key)
            result.append({
                "type": "builtin_tool",
                "provider": {"id": provider_id, "name": provider_id},
                "tool": {"name": tool_name, "params": {}},
            })
        return result

    def chat(self, req: OpenAPIChatReq, account: Account):
        """根据传递的请求+账号信息发起聊天对话，返回数据为块内容或者生成器"""
        # 1.判断当前应用是否属于当前账号
        app = self.app_service.get_app(req.app_id.data, account)

        # 2.判断当前应用是否已发布
        if app.status != AppStatus.PUBLISHED.value:
            raise NotFoundException("该应用不存在或未发布，请核实后重试")

        # 3.判断是否传递了终端用户id，如果传递了则检测终端用户关联的应用
        if req.end_user_id.data:
            end_user = self.get(EndUser, req.end_user_id.data)
            if not end_user or end_user.app_id != app.id:
                raise ForbiddenException("当前账号不存在或不属于该应用，请核实后重试")
        else:
            # 4.如果不存在则创建一个终端用户
            end_user = self.create(
                EndUser,
                **{"tenant_id": account.id, "app_id": app.id},
            )

        # 5.检测是否传递了会话id，如果传递了需要检测会话的归属信息
        if req.conversation_id.data:
            conversation = self.get(Conversation, req.conversation_id.data)
            if (
                    not conversation
                    or conversation.app_id != app.id
                    or conversation.invoke_from != InvokeFrom.SERVICE_API.value
                    or conversation.created_by != end_user.id
            ):
                raise ForbiddenException("该会话不存在，或者不属于该应用/终端用户/调用方式")
        else:
            # 6.如果不存在则创建会话信息
            conversation = self.create(Conversation, **{
                "app_id": app.id,
                "name": "New Conversation",
                "invoke_from": InvokeFrom.SERVICE_API.value,
                "created_by": end_user.id,
            })

        # 7.获取校验后的运行时配置
        app_config = call_config_loader(
            self.app_config_service.get_app_config,
            app,
            persist_changes=False,
        )

        # 8.在落库前解析运行时模型能力，避免带图请求被静默降级
        if hasattr(self.language_model_service, "resolve_runtime_language_model"):
            model_resolution = self.language_model_service.resolve_runtime_language_model(
                app_config.get("model_config", {}),
                image_urls=req.image_urls.data,
                entrypoint=LanguageModelService.ENTRYPOINT_OPENAPI,
            )
            llm = model_resolution.llm
            app_config["capabilities"] = model_resolution.capabilities
        else:
            model_resolution = None
            llm = self.language_model_service.load_language_model(app_config.get("model_config", {}))

        # 9.新建一条消息记录
        message = self.create(Message, **{
            "app_id": app.id,
            "conversation_id": conversation.id,
            "invoke_from": InvokeFrom.SERVICE_API.value,
            "created_by": end_user.id,
            "query": req.query.data,
            "image_urls": req.image_urls.data,
            "status": MessageStatus.NORMAL,
        })

        # 9.1 治理架构接入：通过 OrchestratorService 进行任务分类与 LLM 工具选择
        #     OpenAPI 终端用户不在 account 表中，routing_log.account_id 使用 app owner 的 account_id
        routing_decision = None
        if self.orchestrator_service is not None:
            try:
                routing_decision = self.orchestrator_service.decide(
                    req.query.data,
                    account_id=app.account_id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    image_urls=req.image_urls.data,
                ).to_dict()
            except Exception:
                logger.warning("OpenAPI 调度决策失败，继续原流程", exc_info=True)
                routing_decision = None

        # 10.经上下文编排器提取短期记忆（单一权威）
        orchestrator = ContextOrchestrator(
            db=self.db,
            conversation=conversation,
            model_instance=llm,
        )
        history = orchestrator.build_history(
            message_limit=app_config["dialog_round"],
        )

        # 11.根据应用配置构建运行时工具
        # 传递 runtime_context 包含 conversation_id 和 message_id，供治理审计写入路由日志
        # 11.1 治理联动：当路由决策 needs_tools=True 时，注入 LLM 选择的 builtin 工具
        runtime_app_config = app_config
        if routing_decision and routing_decision.get("needs_tools"):
            extra_tools_config = self._extract_builtin_tools_from_tool_subset(
                routing_decision.get("tool_subset") or {},
                existing_tools=app_config.get("tools", []),
                max_extra=3,
            )
            if extra_tools_config:
                runtime_app_config = {
                    **app_config,
                    "tools": list(app_config.get("tools", [])) + extra_tools_config,
                }
        tools = AppRuntimeService.build_runtime_tools_for_config(
            app_config_service=self.app_config_service,
            retrieval_service=self.retrieval_service,
            skill_service=self.skill_service,
            app_service=self.app_runtime_service,
            account=account,
            app_id=app.id,
            draft_app_config=runtime_app_config,
            flask_app=current_app._get_current_object() if has_app_context() else None,
            runtime_context={
                "app_id": str(app.id),
                "account_id": str(account.id),
                "governance_account_id": str(app.account_id),
                "conversation_id": str(conversation.id),
                "message_id": str(message.id),
            },
            governance_gate=getattr(self.app_runtime_service, 'runtime_tool_governance_gate', None),
            # OpenAPI 入口没有会话级设备选择：统一云端，装配时排除本机工具。
            execution_target=ExecutionTarget.cloud(),
        )

        # 12.根据LLM是否支持tool_call决定使用不同的Agent
        agent_class = FunctionCallAgent if ModelFeature.TOOL_CALL.value in llm.features else ReACTAgent
        agent_binding_prompt_appendix = AppRuntimeService.build_agent_binding_prompt_appendix(
            app_config.get("agent_bindings", [])
        )
        preset_prompt = app_config["preset_prompt"]
        prompt_parts = [preset_prompt.strip()]
        if agent_binding_prompt_appendix:
            prompt_parts.append(agent_binding_prompt_appendix.strip())
        preset_prompt = "\n\n".join(part for part in prompt_parts if part)
        # 规范化 review_config：DB 默认可能是 {}，需合并默认值确保结构完整
        review_config = dict(DEFAULT_APP_CONFIG["review_config"])
        review_config.update(app_config.get("review_config") or {})

        agent = agent_class(
            llm=llm,
            agent_config=AgentConfig(
                user_id=account.id,
                invoke_from=InvokeFrom.SERVICE_API.value,
                max_iteration_count=resolve_agent_max_iterations(),
                preset_prompt=preset_prompt,
                enable_long_term_memory=(app_config.get("long_term_memory") or {}).get("enable", False),
                language_model_service=self.language_model_service,
                tools=tools,
                tool_policy=resolve_tool_policy(self.db),
                review_config=review_config,
                execution_target=ExecutionTarget.cloud(),
            ),
        )

        # 15.定义智能体状态基础数据：摘要/台账统一从分段服务读取
        from internal.service.context_segment_service import ContextSegmentService

        long_term_memory = ContextSegmentService(db=self.db).context_text(
            conversation.id, req.query.data, max_tokens=1500
        )
        agent_state = {
            "messages": [llm.convert_to_human_message(req.query.data, req.image_urls.data)],
            "history": history,
            "long_term_memory": long_term_memory,
        }

        # 16.根据stream类型差异执行不同的代码
        if req.stream.data is True:
            agent_thoughts_dict = {}

            # 在进入生成器之前提取所有需要的 ID，避免 DetachedInstanceError
            end_user_id = str(end_user.id)
            conversation_id = str(conversation.id)
            message_id = str(message.id)
            account_id = account.id
            app_id = app.id

            def handle_stream() -> Generator:
                """流式事件处理器，在Python只要在函数内部使用了yield关键字，那么这个函数的返回值类型肯定是生成器"""
                try:
                    for agent_thought in agent.stream(agent_state):
                        # 提取thought以及answer
                        event_id = str(agent_thought.id)

                        # 将数据填充到agent_thought，便于存储到数据库服务中
                        if agent_thought.event != QueueEvent.PING.value:
                            # 除了agent_message数据为叠加，其他均为覆盖
                            if agent_thought.event == QueueEvent.AGENT_MESSAGE.value:
                                if event_id not in agent_thoughts_dict:
                                    # 初始化智能体消息事件
                                    agent_thoughts_dict[event_id] = agent_thought
                                else:
                                    # 叠加智能体消息
                                    agent_thoughts_dict[event_id] = agent_thoughts_dict[event_id].model_copy(update={
                                        "thought": agent_thoughts_dict[event_id].thought + agent_thought.thought,
                                        "answer": agent_thoughts_dict[event_id].answer + agent_thought.answer,
                                        "latency": agent_thought.latency,
                                    })
                            else:
                                # 处理其他类型事件的消息
                                agent_thoughts_dict[event_id] = agent_thought
                        data = {
                            **agent_thought.model_dump(include={
                                "event", "thought", "observation", "tool", "tool_input", "answer", "latency",
                            }),
                            "id": event_id,
                            "end_user_id": end_user_id,
                            "conversation_id": conversation_id,
                            "message_id": message_id,
                            "task_id": str(agent_thought.task_id),
                        }
                        yield f"event: {agent_thought.event.value}\ndata:{json.dumps(data, ensure_ascii=False, default=str)}\n\n"
                finally:
                    # 22.将消息以及推理过程添加到数据库
                    # 无论 Agent 流正常完成还是异常终止，都尝试落库已收集的推理过程
                    try:
                        self.conversation_service.save_agent_thoughts(
                            account_id=account_id,
                            app_id=app_id,
                            app_config=app_config,
                            conversation_id=conversation_id,
                            message_id=message_id,
                            agent_thoughts=[agent_thought for agent_thought in agent_thoughts_dict.values()],
                        )
                    except Exception:
                        logger.warning("OpenAPI会话落库失败，conversation_id=%s message_id=%s",
                                       conversation_id, message_id, exc_info=True)

            return handle_stream()

        # 17.块内容输出
        agent_result = agent.invoke(agent_state)

        # 18.将消息以及推理过程添加到数据库
        self.conversation_service.save_agent_thoughts(
            account_id=account.id,
            app_id=app.id,
            app_config=app_config,
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=agent_result.agent_thoughts,
        )
        output_payload = build_output_payload(agent_result.answer, agent_result.agent_thoughts)

        return Response(data={
            "id": str(message.id),
            "end_user_id": str(end_user.id),
            "conversation_id": str(conversation.id),
            "query": req.query.data,
            "image_urls": req.image_urls.data,
            "input_parts": build_input_parts(req.query.data, req.image_urls.data),
            "answer": agent_result.answer,
            "answer_parts": output_payload["answer_parts"],
            "artifacts": output_payload["artifacts"],
            "capabilities": model_resolution.capabilities if model_resolution else {},
            "total_token_count": 0,
            "latency": agent_result.latency,
            "agent_thoughts": [{
                "id": str(agent_thought.id),
                "event": agent_thought.event,
                "thought": agent_thought.thought,
                "observation": agent_thought.observation,
                "tool": agent_thought.tool,
                "tool_input": agent_thought.tool_input,
                "latency": agent_thought.latency,
                "created_at": 0,
            } for agent_thought in agent_result.agent_thoughts]
        })
