import json
import logging
import queue
import threading
from contextlib import nullcontext
from typing import Generator, Any
from uuid import UUID
from internal.context import current_app
from injector import inject
from sqlalchemy import desc
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from internal.entity.app_entity import AppStatus
from internal.model import App, Account, Conversation, Message
from internal.exception import NotFoundException, ForbiddenException
from dataclasses import dataclass
from internal.schema.web_app_schema import WebAppChatReq
from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.usage_utils import summarize_agent_thoughts
from internal.core.context import ContextOrchestrator
from internal.core.language_model.entities.model_entity import ModelFeature
from internal.entity.conversation_entity import InvokeFrom, MessageStatus
from internal.entity.execution_target_entity import ExecutionTarget
from .app_config_service import AppConfigService, call_config_loader
from .app_runtime_service import AppRuntimeService
from .conversation_service import ConversationService
from .language_model_service import LanguageModelService
from .orchestrator_service import OrchestratorService
from .retrieval_service import RetrievalService
from .skill_service import SkillService
from .memory.user_memory_recall import recall_user_memory_for_chat
from internal.core.agent.agents import AgentQueueManager
from internal.lib.runtime_context import session_scope
from internal.lib.asset_url_resolver import refresh_asset_url


logger = logging.getLogger(__name__)


@inject
@dataclass
class WebAppService(BaseService):
    """WebApp服务"""
    db: SQLAlchemy
    app_config_service: AppConfigService
    conversation_service: ConversationService
    language_model_service: LanguageModelService
    retrieval_service: RetrievalService
    app_runtime_service: AppRuntimeService | None = None
    skill_service: SkillService | None = None
    orchestrator_service: OrchestratorService | None = None

    @staticmethod
    def _extract_builtin_tools_from_tool_subset(
        tool_subset: dict,
        *,
        existing_tools: list[dict],
        max_extra: int = 3,
    ) -> list[dict]:
        """从 orchestrator 的 tool_subset 中提取 builtin 工具，转换为运行时 tools_config 格式。

        orchestrator 的 tool_subset 已由 LLM 工具选择器（ToolSelectorService）根据查询语义选出
        最相关的工具，此处仅做格式转换与去重。跳过应用已绑定的工具，返回运行时格式（带
        provider/tool 嵌套对象）。
        """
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

    def get_web_app(self, token: str) -> App:
        """根据传递的token获取WebApp实例"""
        # 1.在数据库中查询token对应的应用
        app = self.db.session.query(App).filter(
            App.token == token
        ).one_or_none()

        if not app or app.status != AppStatus.PUBLISHED.value:
            raise NotFoundException("该WebApp不存在 请核实后重试")

        # 2.返回查询的应用
        return app

    def get_web_app_info(self, token: str) -> dict[str, Any]:
        """根据传递的token获取WebApp信息"""
        # 1.获取App基础信息
        app = self.get_web_app(token)

        # 2.根据App基础信息构建LLM
        app_config = call_config_loader(
            self.app_config_service.get_app_config,
            app,
            persist_changes=False,
        )
        if hasattr(self.language_model_service, "describe_runtime_capabilities"):
            capabilities = self.language_model_service.describe_runtime_capabilities(
                app_config.get("model_config", {}),
                entrypoint=LanguageModelService.ENTRYPOINT_WEB_APP,
            )
        else:
            llm = self.language_model_service.load_language_model(app_config.get("model_config", {}))
            capabilities = {
                "features": list(getattr(llm, "features", []) or []),
                "image_input": {
                    "enabled": ModelFeature.IMAGE_INPUT.value in list(getattr(llm, "features", []) or []),
                },
            }

        # 3.提取信息并返回
        return {
            "id": str(app.id),
            "icon": refresh_asset_url(app.icon),
            "name": app.name,
            "description": app.description,
            "app_config": {
                "opening_statement": app_config.get("opening_statement"),
                "opening_questions": app_config.get("opening_questions"),
                "suggested_after_answer": app_config.get("suggested_after_answer"),
                "features": capabilities.get("features", []),
                "capabilities": capabilities,
                "text_to_speech": app_config.get("text_to_speech"),
                "speech_to_text": app_config.get("speech_to_text"),
            }
        }

    def web_app_chat(self, token: str, req: WebAppChatReq, account: Account) -> Generator:
        """根据传递的token凭证+请求与指定的WebApp进行对话"""
        # 1.获取WebApp应用并校验应用是否发布
        app = self.get_web_app(token)

        # 2.检测是否传递了会话id，如果传递了需要校验会话的归属信息
        if req.conversation_id.data:
            conversation = self.get(Conversation, req.conversation_id.data)
            if (
                    not conversation
                    or conversation.app_id != app.id
                    or conversation.invoke_from != InvokeFrom.WEB_APP.value
                    or conversation.created_by != account.id
                    or conversation.is_deleted is True
            ):
                raise ForbiddenException("该会话不存在，或者不属于当前应用/用户/调用方式")
        else:
            # 3.如果没传递conversation_id表示新会话，这时候需要创建一个会话
            conversation = self.create(Conversation, **{
                "app_id": app.id,
                "name": "New Conversation",
                "invoke_from": InvokeFrom.WEB_APP.value,
                "created_by": account.id,
            })

        # 4.获取校验后的运行时配置
        app_config = call_config_loader(
            self.app_config_service.get_app_config,
            app,
            persist_changes=False,
        )

        # 5.在落库前解析运行时模型能力，避免带图请求被静默降级
        if hasattr(self.language_model_service, "resolve_runtime_language_model"):
            model_resolution = self.language_model_service.resolve_runtime_language_model(
                app_config.get("model_config", {}),
                image_urls=req.image_urls.data,
                entrypoint=LanguageModelService.ENTRYPOINT_WEB_APP,
            )
            llm = model_resolution.llm
            app_config["capabilities"] = model_resolution.capabilities
        else:
            llm = self.language_model_service.load_language_model(app_config.get("model_config", {}))

        # 6.新建一条消息记录
        message = self.create(
            Message,
            app_id=app.id,
            conversation_id=conversation.id,
            invoke_from=InvokeFrom.WEB_APP.value,
            created_by=account.id,
            query=req.query.data,
            image_urls=req.image_urls.data,
            status=MessageStatus.NORMAL,
        )

        # 6.1 治理架构接入：通过 OrchestratorService 进行任务分类与 LLM 工具选择。
        #     WebApp 访客不在 account 表中，routing_log.account_id 使用 app owner 的 account_id
        #     （与 build_runtime_tools_for_config 的 governance_account_id 保持一致）。
        #     未注入 OrchestratorService 或决策异常时回退到既有 stream_agent_events 流程。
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
            except Exception as exc:
                logger.warning("WebApp 调度决策失败，继续原流程: %s", exc)
                routing_decision = None

        # 仅在拿到有效（非 fallback）路由决策时记录日志
        if routing_decision is not None and routing_decision.get("intent") != "fallback":
            logger.info(
                "WebApp 路由决策 intent=%s execution_mode=%s needs_tools=%s tool_count=%d",
                routing_decision.get("intent"),
                routing_decision.get("execution_mode"),
                routing_decision.get("needs_tools"),
                len((routing_decision.get("tool_subset") or {}).get("selected_tools", [])),
            )

        # 7.经上下文编排器提取短期记忆（单一权威）
        orchestrator = ContextOrchestrator(
            db=self.db,
            conversation=conversation,
            model_instance=llm,
        )
        history = orchestrator.build_history(
            message_limit=app_config["dialog_round"],
        )

        # 7.5 附件预处理（2026-12-05 审计补）：音频/视频/文档交给视觉模型/ASR
        # 写成文字，主 LLM 只吃精炼文本 + 少量关键帧。
        #
        # 此前本入口只在**记忆写入**用到 audio/video（见 `_write_memory`），
        # 本轮上下文里完全没有附件内容，`file_urls` 更是从未被读 ——
        # 而 `WebAppChatReq` 声明了它们、前端也在发。
        # 现与首页助手共用唯一实现（`attachment_context.prepare_attachment_context`）。
        from internal.core.agent.attachment_context import prepare_attachment_context

        attachment_ctx = prepare_attachment_context(
            req=req,
            account_id=str(account.id),
            # 公开应用在浏览器里跑：没有绑定的桌面设备，本机文件不可达
            device_id="",
            session_id=str(conversation.id),
        )
        if attachment_ctx.notes:
            # 让用户知道附件被如何处理（摘要/部分失败），而不是静默
            try:
                yield "event: attachment_notes\ndata:" + json.dumps(
                    {"notes": attachment_ctx.notes}, ensure_ascii=False
                ) + "\n\n"
            except Exception:
                logger.debug("下发附件处理说明失败（忽略）", exc_info=True)
        # 附件文本拼在本轮 query 之前（与首页助手同一口径）；无附件时为空串
        effective_query = (
            f"{attachment_ctx.text}\n\n{req.query.data}"
            if attachment_ctx.text else req.query.data
        )
        if attachment_ctx.keyframes:
            try:
                req.image_urls.data = list(req.image_urls.data or []) + list(
                    attachment_ctx.keyframes
                )
            except Exception:
                logger.debug("关键帧并入 image_urls 失败（忽略）", exc_info=True)

        # 8.根据应用配置构建运行时工具
        # 传递 runtime_context 包含 conversation_id 和 message_id，供治理审计写入路由日志
        # governance_account_id 使用 app owner 的 account_id（FK 有效），
        # 因为 WebApp 访客不在 account 表中，不能直接作为 routing_log.account_id FK
        # 8.1 治理联动：当路由决策 needs_tools=True 时，把 orchestrator 选出的 builtin 工具
        #     自动注入到运行时工具列表，避免应用未绑定工具时无法调用基础能力（如时间查询）。
        #     仅注入 builtin 工具（最稳定，无需额外凭证），并跳过应用已绑定的工具去重。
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
                logger.info(
                    "WebApp 注入 LLM 选择的 builtin 工具 count=%d tools=%s",
                    len(extra_tools_config),
                    [t["tool"]["name"] for t in extra_tools_config],
                )
        tools = AppRuntimeService.build_runtime_tools_for_config(
            app_config_service=self.app_config_service,
            retrieval_service=self.retrieval_service,
            skill_service=self.skill_service,
            app_service=self.app_runtime_service,
            account=account,
            app_id=app.id,
            draft_app_config=runtime_app_config,
            flask_app=current_app._get_current_object(),
            runtime_context={
                "app_id": str(app.id),
                "account_id": str(account.id),
                "governance_account_id": str(app.account_id),
                "conversation_id": str(conversation.id),
                "message_id": str(message.id),
            },
            governance_gate=getattr(self.app_runtime_service, 'runtime_tool_governance_gate', None),
            # WebApp 运行没有会话级设备选择：统一云端，装配时排除本机工具。
            execution_target=ExecutionTarget.cloud(),
        )

        # 9.复用运行时Agent工厂，确保已发布WebApp与调试态应用共用推理强度与执行器选择
        runtime_flask_app = current_app._get_current_object()
        agent = AppRuntimeService.create_runtime_agent(
            llm=llm,
            account=account,
            draft_app_config=app_config,
            tools=tools,
            reasoning_effort=str(req.reasoning_effort.data or "") or "medium",
            flask_app=runtime_flask_app,
            invoke_from=InvokeFrom.WEB_APP.value,
        )

        # 13.任务生命周期与 SSE 解耦：后台 worker 线程完整消费 Agent 流并负责落库，
        #     SSE 生成器只负责转发事件。即使前端断线/刷新，任务仍在后台继续，
        #     确认授权后结果也会写入数据库，供会话恢复时读取。
        from internal.service.context_segment_service import ContextSegmentService

        long_term_memory = ContextSegmentService(db=self.db).context_text(
            conversation.id, req.query.data, max_tokens=1500
        )
        # 记忆读回闭环：WebApp 需登录，account 即当前登录用户，故与首页助手/我的应用
        # 一致地注入其长期记忆（fail-open，不阻断对话）。
        # 机密记忆确认卡片暂只接入首页助手/管理端对话；此处保留召回文本提示
        # （命中机密时 outcome.text 已含「请先确认」的模型提示），功能不退化。
        user_memory_text = recall_user_memory_for_chat(
            account_id=account.id,
            query=req.query.data,
            conversation_id=str(conversation.id),
        ).text
        sse_queue: "queue.Queue[Any]" = queue.Queue()
        _SENTINEL = object()

        def _persist_thoughts(agent_thoughts: dict[str, Any]) -> None:
            try:
                self.conversation_service.save_agent_thoughts(
                    account_id=account.id,
                    app_id=app.id,
                    app_config=app_config,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    agent_thoughts=[thought for thought in agent_thoughts.values()],
                )
            except Exception:
                logger.warning(
                    "WebApp会话落库失败，conversation_id=%s message_id=%s",
                    conversation.id,
                    message.id,
                    exc_info=True,
                )

        def _agent_worker() -> None:
            agent_thoughts: dict[str, Any] = {}
            app_ctx = (
                runtime_flask_app.app_context()
                if runtime_flask_app is not None
                else nullcontext()
            )
            # session_scope 与 app_context 组合：worker 线程退出时归还
            # scoped_session，否则落库/reload 期间的事务会悬空占用连接。
            with app_ctx, session_scope():
                try:
                    for agent_thought in agent.stream({
                        # effective_query 已含附件文本（prepare_attachment_context 渲染）；
                        # 落库与记忆写入仍用 req.query.data（用户原文），不要混用。
                        "messages": [llm.convert_to_human_message(effective_query, req.image_urls.data)],
                        "history": history,
                        "long_term_memory": long_term_memory,
                        "user_memory": user_memory_text,
                    }):
                        event_id = str(agent_thought.id)
                        if agent_thought.event != QueueEvent.PING.value:
                            if agent_thought.event == QueueEvent.AGENT_MESSAGE.value:
                                if event_id not in agent_thoughts:
                                    agent_thoughts[event_id] = agent_thought
                                else:
                                    agent_thoughts[event_id] = agent_thoughts[event_id].model_copy(update={
                                        "thought": agent_thoughts[event_id].thought + agent_thought.thought,
                                        "message": agent_thought.message,
                                        "message_token_count": agent_thought.message_token_count,
                                        "message_unit_price": agent_thought.message_unit_price,
                                        "message_price_unit": agent_thought.message_price_unit,
                                        "answer": agent_thoughts[event_id].answer + agent_thought.answer,
                                        "answer_token_count": agent_thought.answer_token_count,
                                        "answer_unit_price": agent_thought.answer_unit_price,
                                        "answer_price_unit": agent_thought.answer_price_unit,
                                        "total_token_count": agent_thought.total_token_count,
                                        "total_price": agent_thought.total_price,
                                        "latency": agent_thought.latency,
                                    })
                            else:
                                agent_thoughts[event_id] = agent_thought
                        usage_summary = summarize_agent_thoughts(agent_thoughts.values())
                        data = {
                            **agent_thought.model_dump(include={
                                "event", "thought", "observation", "tool", "tool_input", "answer",
                                "total_token_count", "total_price", "latency",
                            }),
                            "aggregate_total_token_count": usage_summary.total_token_count,
                            "aggregate_total_price": usage_summary.total_price,
                            "aggregate_latency": usage_summary.latency,
                            "id": event_id,
                            "conversation_id": str(conversation.id),
                            "message_id": str(message.id),
                            "task_id": str(agent_thought.task_id),
                        }
                        sse_queue.put(
                            f"event: {agent_thought.event.value}\n"
                            f"data:{json.dumps(data, ensure_ascii=False, default=str)}\n\n"
                        )
                except Exception:
                    logger.exception(
                        "WebApp Agent worker 异常，conversation_id=%s message_id=%s",
                        conversation.id,
                        message.id,
                    )
                finally:
                    # 无论客户端是否断线，worker 都会在任务真正结束后落库。
                    _persist_thoughts(agent_thoughts)
                    sse_queue.put(_SENTINEL)
                    # 应用内对话写入记忆：WebApp 需登录，account 即当前登录用户。
                    # 统一走 MemoryWriteDispatcher（Celery `memory` 队列）：此前是
                    # **同步**调用，既拖慢 worker 收尾、又缺少持久化与重试——三入口里
                    # 唯一与另两个不一致的写法（2026-11-12 收敛）。
                    try:
                        answer_text = "".join(
                            str(getattr(thought, "answer", "") or "")
                            for thought in agent_thoughts.values()
                        ).strip()
                        if answer_text:
                            from internal.service.memory.memory_write_dispatcher import (
                                MemoryWriteDispatcher,
                            )

                            MemoryWriteDispatcher.enqueue_user(
                                account_id=str(account.id),
                                query=req.query.data,
                                ai_response=answer_text,
                                conversation_id=str(conversation.id),
                                image_urls=list(
                                    getattr(getattr(req, "image_urls", None), "data", []) or []
                                ),
                                audio_urls=list(
                                    getattr(getattr(req, "audio_urls", None), "data", []) or []
                                ),
                                video_urls=list(
                                    getattr(getattr(req, "video_urls", None), "data", []) or []
                                ),
                            )
                    except Exception:
                        logger.warning(
                            "WebApp 记忆写入调度失败（不影响对话），conversation_id=%s",
                            conversation.id,
                            exc_info=True,
                        )

        worker = threading.Thread(target=_agent_worker, daemon=True)
        worker.start()

        try:
            while True:
                try:
                    item = sse_queue.get(timeout=15)
                except queue.Empty:
                    yield ": keep-alive\n\n"
                    continue
                if item is _SENTINEL:
                    break
                if isinstance(item, str):
                    yield item
        finally:
            # SSE 客户端断线时只停止转发，不关闭 worker 线程；
            # worker 会继续完成 Agent 执行并持久化结果。
            if worker.is_alive():
                worker.join(timeout=1)

    def stop_web_app_chat(self, token: str, task_id: UUID, account: Account):
        """根据传递的token+task_id停止与指定WebApp对话"""
        # 1.获取WebApp应用并校验应用是否发布
        self.get_web_app(token)

        # 2.调用智能体队列管理器停止特定服务
        AgentQueueManager.set_stop_flag(task_id, InvokeFrom.WEB_APP.value, account.id)

    def get_conversations(
            self,
            token: str,
            is_pinned: bool,
            account: Account,
            current_page: int = 1,
            page_size: int = 20,
    ) -> list[Conversation]:
        """根据传递的token+is_pinned+account获取指定账号在该WebApp下的会话列表信息"""
        # 1.获取WebApp应用并校验应用是否发布
        app = self.get_web_app(token)

        safe_current_page = max(1, int(current_page or 1))
        safe_page_size = max(1, min(int(page_size or 20), 100))
        offset = (safe_current_page - 1) * safe_page_size

        # 2.筛选过滤并查询数据
        conversations = self.db.session.query(Conversation).filter(
            Conversation.app_id == app.id,
            Conversation.created_by == account.id,
            Conversation.invoke_from == InvokeFrom.WEB_APP.value,
            Conversation.is_pinned == is_pinned,
            Conversation.is_deleted == False
        ).order_by(desc("created_at")).offset(offset).limit(safe_page_size).all()

        return conversations
