import logging
from dataclasses import dataclass
from typing import Generator

from internal.context import current_app, has_app_context
from injector import inject

from internal.core.context import ContextOrchestrator
from internal.entity.app_entity import AppStatus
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
        runtime_app_config = AppRuntimeService.apply_governance_tool_subset(
            app_config, routing_decision, max_extra=3
        )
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

        # 12.复用应用运行时统一 Agent 工厂（技能/绑定/MCP 附录、推理强度、执行器选择一致）
        agent = AppRuntimeService.create_runtime_agent(
            llm=llm,
            account=account,
            draft_app_config=app_config,
            tools=tools,
            reasoning_effort="medium",
            flask_app=current_app._get_current_object() if has_app_context() else None,
            language_model_service=self.language_model_service,
            invoke_from=InvokeFrom.SERVICE_API.value,
        )

        # 15.定义智能体状态基础数据：摘要/台账统一从分段服务读取
        from internal.service.context_segment_service import ContextSegmentService

        long_term_memory = ContextSegmentService(db=self.db).context_text(
            conversation.id, req.query.data, max_tokens=1500
        )
        query_text = req.query.data
        image_urls = list(req.image_urls.data or [])
        agent_state = AppRuntimeService.build_agent_state(
            llm=llm,
            query=query_text,
            image_urls=image_urls,
            history=history,
            long_term_memory=long_term_memory,
        )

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
                """流式事件处理器：应用运行时统一帧格式 + 共用累积/落库。"""
                from internal.service.model_failover_context import model_failover_scope

                try:
                    with model_failover_scope(
                        account_id=account_id,
                        message_id=message_id,
                        conversation_id=conversation_id,
                        invoke_from=InvokeFrom.SERVICE_API.value,
                        entrypoint="openapi_chat",
                        trigger_kind="user_turn",
                        activity_kind="openapi_message",
                        activity_id=message_id,
                    ):
                        for agent_thought in AppRuntimeService.iter_agent_stream(
                            agent,
                            llm=llm,
                            query=query_text,
                            image_urls=image_urls,
                            history=history,
                            long_term_memory=long_term_memory,
                            agent_thoughts=agent_thoughts_dict,
                        ):
                            yield AppRuntimeService.format_agent_event_frame(
                                agent_thought,
                                agent_thoughts_dict,
                                conversation_id=conversation_id,
                                message_id=message_id,
                                extra={"end_user_id": end_user_id},
                            )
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

        # 17.块内容输出（用户触发：归用户并绑定当前消息）
        from internal.service.model_failover_context import model_failover_scope as _mfs

        with _mfs(
            account_id=account.id,
            message_id=message.id,
            conversation_id=conversation.id,
            invoke_from=InvokeFrom.SERVICE_API.value,
            entrypoint="openapi_chat",
            trigger_kind="user_turn",
            activity_kind="openapi_message",
            activity_id=str(message.id),
        ):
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