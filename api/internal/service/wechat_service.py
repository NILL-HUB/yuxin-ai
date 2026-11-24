from dataclasses import dataclass
from types import SimpleNamespace
from threading import Thread
from typing import Any
from uuid import UUID
import logging

from internal.service.tool_policy_resolver import resolve_tool_policy
from internal.context import current_app
from injector import inject
from sqlalchemy import desc
from wechatpy import parse_message
from wechatpy.exceptions import InvalidSignatureException
from wechatpy.replies import TextReply
from wechatpy.utils import check_signature

from internal.core.agent.agents import FunctionCallAgent, ReACTAgent
from internal.core.agent.entities.agent_entity import (
    AgentConfig,
    resolve_agent_max_iterations,
)
from internal.core.language_model.entities.model_entity import ModelFeature
from internal.entity.app_entity import AppStatus, DEFAULT_APP_CONFIG
from internal.entity.conversation_entity import MessageStatus, InvokeFrom
from internal.entity.execution_target_entity import ExecutionTarget
from internal.entity.platform_entity import WechatConfigStatus
from internal.exception import FailException
from internal.model import App, WechatEndUser, EndUser, Message, WechatMessage, Conversation
from pkg.sqlalchemy import SQLAlchemy
from .app_config_service import AppConfigService, call_config_loader
from .app_runtime_service import AppRuntimeService
from .base_service import BaseService
from .conversation_service import ConversationService
from .im_voice_service import ImVoiceService
from .language_model_service import LanguageModelService
from .orchestrator_service import OrchestratorService
from .retrieval_service import RetrievalService
from .skill_service import SkillService


logger = logging.getLogger(__name__)


@inject
@dataclass
class WechatService(BaseService):
    """微信公众号服务"""
    db: SQLAlchemy
    retrieval_service: RetrievalService
    app_config_service: AppConfigService
    conversation_service: ConversationService
    language_model_service: LanguageModelService
    app_runtime_service: AppRuntimeService | None = None
    skill_service: SkillService | None = None
    orchestrator_service: OrchestratorService | None = None
    im_voice_service: ImVoiceService | None = None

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

    def wechat(self, app_id: UUID, method: str = "GET", body: bytes | None = None, query: dict | None = None):
        """微信公众号(订阅号/服务号)校验与消息推送, 运行逻辑参考`Agent对接微信公众号思路.drawio`

        Quart 单栈下不再访问 Flask request 上下文：HTTP 数据（method/body/query）
        由路由层从 Quart request 提取后显式传入。
        """
        # 1.根据传递的app_id获取应用信息，并校验应用是否已发布
        app = self.get(App, app_id)
        if not app or app.status != AppStatus.PUBLISHED:
            # 2.根据不同的请求方法返回不同的数据，GET请求抛出错误、POST请求返回提示信息
            return self._wechat_business_reply(
                "该应用未发布或不存在，无法使用，请核实后重试", method, body
            )

        # 3.获取应用的Wechat发布配置信息，并根据GET/POST返回不同的数据
        wechat_config = app.wechat_config
        if wechat_config.status != WechatConfigStatus.CONFIGURED:
            return self._wechat_business_reply(
                "该应用未发布到微信公众号，无法使用，请核实后重试", method, body
            )

        # 4.校验签名：GET（接入校验）与 POST（消息推送）都必须验签。
        #    历史缺陷：仅 GET 验签，任何人伪造 POST 即可绕过微信平台向应用注入消息。
        signature = (query or {}).get("signature")
        timestamp = (query or {}).get("timestamp")
        nonce = (query or {}).get("nonce")
        try:
            check_signature(wechat_config.wechat_token, signature, timestamp, nonce)
        except InvalidSignatureException:
            if method == "GET":
                raise FailException("微信公众号服务器配置接入失败")
            raise FailException("微信公众号回调签名校验失败，拒绝处理")

        # 5.校验通过，根据不同的方法执行不同的操作：GET 原样回显 echostr，POST 推送数据
        if method == "GET":
            return (query or {}).get("echostr")
        else:
            # 6.验签通过后才解析消息体：未认证输入不进入 XML 解析，
            #   且非法 XML 转为明确业务异常而不是 500。
            msg = self._parse_message(body)

            # 7.校验发送的消息类型，支持文本与语音笔记（语音先转写为文本再走 Agent）
            if msg.type not in ("text", "voice"):
                reply = TextReply(content="抱歉，该Agent目前暂时只支持文本和语音消息。", message=msg)
                return reply.render()

            # 8.获取消息内容与发送方账号(FromUserName/openid)，语音消息先转写
            if msg.type == "voice":
                try:
                    content = self._transcribe_wechat_voice(wechat_config, msg)
                except Exception as exc:
                    logger.warning("微信语音转写失败", exc_info=True)
                    reply = TextReply(content=f"语音识别失败：{exc}", message=msg)
                    return reply.render()
                if not content:
                    reply = TextReply(content="没有识别到语音内容，请重新发送。", message=msg)
                    return reply.render()
            else:
                content = msg.content
            openid = msg.target
            wechat_end_user = self.db.session.query(WechatEndUser).filter(
                WechatEndUser.openid == openid,
                WechatEndUser.app_id == app.id,
            ).one_or_none()

            # 9.如果wechat_end_user不存在则创建终端用户并关联记录
            if not wechat_end_user:
                with self.db.auto_commit():
                    # 10.新增终端用户并刷新获取id
                    end_user = EndUser(tenant_id=app.account_id, app_id=app.id)
                    self.db.session.add(end_user)
                    self.db.session.flush()

                    # 11.新增微信终端用户
                    wechat_end_user = WechatEndUser(
                        openid=openid,
                        app_id=app.id,
                        end_user_id=end_user.id,
                    )
                    self.db.session.add(wechat_end_user)

            # 12.判断消息的内容是否为1，并查询未推送的消息内容
            if content.strip() == "1":
                # 13.查询微信消息记录
                wechat_message = self.db.session.query(WechatMessage).filter(
                    WechatMessage.wechat_end_user_id == wechat_end_user.id,
                ).order_by(desc("created_at")).first()

                # 14.检测微信消息是否存在并且未推送消息
                if wechat_message and wechat_message.is_pushed is False:
                    # 15.查询微信消息关联的Agent消息
                    message = self.get(Message, wechat_message.message_id)

                    # 16.当消息记录存在时才执行推送操作
                    if message:
                        push_content = ""
                        # 17.根据不同的消息状态执行不同的操作
                        if message.status in [MessageStatus.NORMAL, MessageStatus.STOP]:
                            # 18.单独处理答案已生成或未生成的场景
                            if message.answer.strip() != "":
                                push_content = message.answer.strip()
                                self.update(wechat_message, is_pushed=True)
                            else:
                                push_content = "该Agent智能体任务正在处理中，请稍后重新回复`1`获取结果。"
                        elif message.status == MessageStatus.TIMEOUT:
                            push_content = "该Agent智能体处理任务超时，请重新发起提问。"
                        elif message.status == MessageStatus.ERROR:
                            push_content = f"该Agent智能体处理任务出错，请重新发起提问，错误信息: {message.error}。"
                        reply = TextReply(content=push_content, message=msg)
                        return reply.render()

            # 19.消息不存在或者已推送，则将`1`作为普通输入，获取校验后的Agent运行时配置
            app_config = call_config_loader(
                self.app_config_service.get_app_config,
                app,
                persist_changes=False,
            )

            # 20.创建一条消息记录与微信消息推送记录
            conversation = wechat_end_user.conversation
            message = self.create(Message, **{
                "app_id": app.id,
                "conversation_id": conversation.id,
                "invoke_from": InvokeFrom.SERVICE_API.value,
                "created_by": wechat_end_user.end_user_id,
                "query": content,
                "image_urls": [],
                "status": MessageStatus.NORMAL,
            })
            self.create(WechatMessage, **{
                "wechat_end_user_id": wechat_end_user.id,
                "message_id": message.id,
                "is_pushed": False,
            })

            # 21.创建子线程，在子线程中运行Agent并对话
            thread = Thread(
                target=self._thread_chat,
                kwargs={
                    "flask_app": current_app._get_current_object(),
                    "app_id": app.id,
                    "app_config": app_config,
                    "conversation_id": conversation.id,
                    "message_id": message.id,
                    "query": content,
                }
            )
            thread.start()

            # 22.响应提示信息
            reply = TextReply(content="思考中，请回复“1”获取结果。", message=msg)
            return reply.render()

    @staticmethod
    def _parse_message(body: bytes | None):
        """解析微信 XML 消息；非法 body 转为明确业务异常，避免 500。"""
        try:
            return parse_message(body or b"")
        except Exception as exc:  # XML 语法错误 / 缺字段等客户端问题
            logger.warning("微信消息解析失败: %s", exc)
            raise FailException("微信消息格式非法，无法处理")

    @staticmethod
    def _wechat_business_reply(content: str, method: str, body: bytes | None):
        """未发布/未配置时的业务回复：GET 抛业务异常；POST 返回微信 XML 文案。

        非法 XML 无法构造 TextReply，退化为业务异常（业务信封 200），
        保证公开回调不因 malformed 请求返回 500。
        """
        if method == "GET":
            raise FailException(content)
        try:
            msg = parse_message(body or b"")
        except Exception as exc:
            logger.warning("微信业务提示回复失败（消息体非法）: %s", exc)
            raise FailException(content)
        return TextReply(content=content, message=msg).render()

    def _transcribe_wechat_voice(self, wechat_config: Any, msg: Any) -> str:
        """优先使用微信自带语音识别结果，否则下载媒体走平台 ASR。"""
        recognition = str(getattr(msg, "recognition", "") or "").strip()
        if recognition:
            return recognition
        service = self.im_voice_service
        if service is None:
            from app.http.module import injector

            service = injector.get(ImVoiceService)
        return service.transcribe_wechat_voice(
            wechat_config,
            str(getattr(msg, "media_id", "") or ""),
            audio_format=str(getattr(msg, "format", "") or "amr"),
        )

    def _thread_chat(
            self,
            flask_app: Any,
            app_id: UUID,
            app_config: dict[str, Any],
            message_id: UUID,
            conversation_id: UUID,
            query: str,
    ):
        """使用子线程创建会话信息，避免数据处理超过5s"""
        from internal.lib.runtime_context import app_session_scope

        # 自建线程必须用 app_session_scope：退出时归还 session，
        # 否则本线程内的大量 DB 读写会以 idle in transaction 悬空占用连接。
        with app_session_scope():
            # 1.从语言模型中根据模型配置获取模型实例
            app = self.get(App, app_id)
            llm = self.language_model_service.load_language_model(app_config.get("model_config", {}))

            # 1.1 治理架构接入：通过 OrchestratorService 进行任务分类与 LLM 工具选择
            #     微信终端用户不在 account 表中，routing_log.account_id 使用 app owner 的 account_id
            routing_decision = None
            if self.orchestrator_service is not None:
                try:
                    routing_decision = self.orchestrator_service.decide(
                        query,
                        account_id=app.account_id,
                        conversation_id=conversation_id,
                        message_id=message_id,
                    ).to_dict()
                except Exception:
                    logger.warning("WeChat 调度决策失败，继续原流程", exc_info=True)
                    routing_decision = None

            # 2.经上下文编排器提取短期记忆（单一权威）
            from internal.core.context import ContextOrchestrator

            conversation = self.get(Conversation, conversation_id)
            orchestrator = ContextOrchestrator(
                db=self.db,
                conversation=conversation,
                model_instance=llm,
            )
            history = orchestrator.build_history(
                message_limit=app_config["dialog_round"],
            )

            # 3.根据应用配置构建运行时工具
            # 传递 runtime_context 包含 conversation_id 和 message_id，供治理审计写入路由日志
            # 3.1 治理联动：当路由决策 needs_tools=True 时，注入 LLM 选择的 builtin 工具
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
                account=SimpleNamespace(id=app.account_id),
                app_id=app.id,
                draft_app_config=runtime_app_config,
                # flask_app 已是调用方传入的真实应用容器（current_app._get_current_object()
                # 的结果），此处不得再次解引用，否则线程内抛 AttributeError。
                flask_app=flask_app,
                runtime_context={
                    "app_id": str(app.id),
                    "account_id": str(app.account_id),
                    "governance_account_id": str(app.account_id),
                    "conversation_id": str(conversation.id),
                    "message_id": str(message_id),
                },
                governance_gate=getattr(self.app_runtime_service, 'runtime_tool_governance_gate', None),
                # 微信入口没有会话级设备选择：统一云端，装配时排除本机工具。
                execution_target=ExecutionTarget.cloud(),
            )

            # 4.根据LLM是否支持tool_call决定使用不同的Agent
            agent_class = FunctionCallAgent if ModelFeature.TOOL_CALL in llm.features else ReACTAgent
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
                    user_id=app.account_id,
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

            # 5.定义智能体状态基础数据：摘要/台账统一从分段服务读取
            from internal.service.context_segment_service import ContextSegmentService

            agent_state = {
                "messages": [llm.convert_to_human_message(query, [])],
                "history": history,
                "long_term_memory": ContextSegmentService(db=self.db).latest_summary(
                    conversation.id
                ),
            }

            # 6.调用智能体获取执行结果
            agent_result = agent.invoke(agent_state)

            # 7.将数据存储到数据库中，包含会话、消息、推理过程
            self.conversation_service.save_agent_thoughts(
                account_id=app.account_id,
                app_id=app.id,
                app_config=app_config,
                conversation_id=conversation.id,
                message_id=message_id,
                agent_thoughts=agent_result.agent_thoughts,
            )
