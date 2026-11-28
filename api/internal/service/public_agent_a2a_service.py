import json
import logging
import re
import threading
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Generator
from uuid import UUID

from internal.context import current_app, has_app_context, is_active_app
from injector import inject
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from internal.entity.app_entity import AppStatus
from internal.entity.cancel_token_entity import CancelToken
from internal.entity.conversation_entity import InvokeFrom, MessageStatus
from internal.exception import NotFoundException, ValidateErrorException
from internal.lib.helper import build_input_parts, build_output_payload
from internal.lib.runtime_context import session_scope
from internal.model import Account, App, Conversation, Message, MessageAgentThought, PersonaListing
from internal.service.assistant_agent_resolver import (
    try_resolve_assistant_agent_app_id,
)
from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.usage_utils import summarize_agent_thoughts
from sqlalchemy import desc
from sqlalchemy.orm import selectinload
from pkg.sqlalchemy import SQLAlchemy

from .app_config_service import AppConfigService, call_config_loader
from .app_runtime_service import AppRuntimeService
from .base_service import BaseService
from .conversation_service import ConversationService
from .language_model_service import LanguageModelService
from .public_agent_registry_service import PublicAgentRegistryService


logger = logging.getLogger(__name__)

_PUBLIC_A2A_STOPPED_ANSWER = "（响应已停止）"


@inject
@dataclass
class PublicAgentA2AService(BaseService):
    """公共Agent的A2A协议服务。"""

    db: SQLAlchemy
    app_runtime_service: AppRuntimeService
    app_config_service: AppConfigService
    language_model_service: LanguageModelService
    public_agent_registry_service: PublicAgentRegistryService
    conversation_service: ConversationService | None = None

    def __post_init__(self) -> None:
        self._cancel_lock = threading.Lock()
        self._cancel_tokens: dict[str, CancelToken] = {}

    def convert_public_agent_route_to_tool(self, account_id: UUID) -> BaseTool:
        """将公共Agent路由能力转换成LangChain工具。"""
        flask_app = current_app._get_current_object() if has_app_context() else None
        from internal.service.system_prompt_library_service import SystemPromptLibraryService
        tool_description = SystemPromptLibraryService().get_prompt_or_default(
            "public_agent_route_tool_description"
        )
        # 排除助手自身：委派检索时不能把助手应用当成"公共 Agent"再委派给自己。
        # 助手应用 id 统一走权威解析（`assistant_agent_resolver`），不再直读 env
        # `ASSISTANT_AGENT_ID` —— 该 env 在生产曾是悬空 id，直读会让排除列表形同
        # 虚设（拿一个不存在的 id 去排除）。解析失败返回 None，退化为"不排除"。
        assistant_agent_id = str(try_resolve_assistant_agent_app_id(self.db) or "")

        class PublicAgentRouteInput(BaseModel):
            """公共Agent路由工具输入结构"""

            query: str = Field(description="需要委派给公共Agent处理的用户问题")

        @tool(
            "route_public_agents",
            args_schema=PublicAgentRouteInput,
            description=tool_description or None,
        )
        def route_public_agents(query: str) -> dict[str, Any]:
            """当用户明确要求使用某个已有智能体回答，或当前问题更适合交给已发布公共/垂直/Agent这样的细分具体问题处理时，优先调用该工具。它会先检索公开Agent，再筛选出真正相关的候选，最后按A2A协议依次调用，最多返回3个相关Agent的结果。对于“请使用xx智能体回答”“让xxAgent来回答”“帮我解决xx”“帮我解决xx等垂直问题”等这类请求，必须优先使用本工具，禁止改用 `create_app` 新建应用。"""
            if flask_app is not None and not is_active_app(flask_app):
                with flask_app.app_context(), session_scope():
                    return self.route_public_agents(
                        query=query,
                        caller_account_id=account_id,
                        assistant_agent_id=assistant_agent_id,
                        flask_app=flask_app,
                    )

            return self.route_public_agents(
                query=query,
                caller_account_id=account_id,
                assistant_agent_id=assistant_agent_id,
                flask_app=flask_app,
            )

        return route_public_agents

    def route_public_agents(
        self,
        query: str,
        caller_account_id: UUID,
        limit: int = 3,
        assistant_agent_id: str = "",
        flask_app: Any | None = None,
    ) -> dict[str, Any]:
        """先检索，再委派公开Agent处理问题。"""
        normalized_query = str(query or "").strip()
        if not normalized_query:
            return {"matches": [], "delegated_results": [], "message": "用户问题为空，无法委派公共Agent"}

        # 兜底同样走权威解析（不直读 env）：工具构造时已解析一次，这里只在
        # 未传入时补一次，避免闭包变量为空导致排除失效。
        resolved_assistant_agent_id = str(
            assistant_agent_id or try_resolve_assistant_agent_app_id(self.db) or ""
        ).strip()
        matches = self.public_agent_registry_service.search_public_apps(
            query=normalized_query,
            limit=limit,
            metadata_filter={"is_public": True},
            exclude_app_ids=[resolved_assistant_agent_id] if resolved_assistant_agent_id else [],
        )

        selected_matches, filtered_out_matches, selection_reason = self._select_relevant_matches(
            query=normalized_query,
            matches=matches,
            limit=limit,
        )

        delegated_results = []
        for match in selected_matches:
            persona_result = self._invoke_persona_match(
                match=match,
                query=normalized_query,
                caller_account_id=caller_account_id,
            )
            if persona_result is not None:
                delegated_results.append(persona_result)
                continue
            try:
                response = self.send_message(
                    app_id=match["app_id"],
                    payload={
                        "message": {
                            "role": "user",
                            "parts": [{"type": "text", "text": normalized_query}],
                        },
                        "metadata": {"caller_account_id": str(caller_account_id)},
                    },
                    flask_app=flask_app,
                )
                delegated_results.append(
                    {
                        "app_id": match["app_id"],
                        "name": match["name"],
                        "description": match["description"],
                        "a2a_card_url": match["a2a_card_url"],
                        "a2a_message_url": match["a2a_message_url"],
                        "answer": self._extract_answer_text(response),
                        "status": response.get("metadata", {}).get("status", ""),
                        "error": response.get("metadata", {}).get("error", ""),
                    }
                )
            except Exception as exc:
                delegated_results.append(
                    {
                        "app_id": match["app_id"],
                        "name": match["name"],
                        "description": match["description"],
                        "a2a_card_url": match["a2a_card_url"],
                        "a2a_message_url": match["a2a_message_url"],
                        "answer": "",
                        "status": "error",
                        "error": str(exc),
                    }
                )

        return {
            "matches": matches,
            "selected_matches": selected_matches,
            "filtered_out_matches": filtered_out_matches,
            "delegated_results": delegated_results,
            "selection_reason": selection_reason,
            "message": (
                "已筛选并委派相关公共Agent"
                if selected_matches
                else "未找到足够相关的公共Agent"
            ),
        }

    def _invoke_persona_match(
        self,
        *,
        match: dict[str, Any],
        query: str,
        caller_account_id: UUID,
    ) -> dict[str, Any] | None:
        """分身统一走 PersonaRuntimeService（按次计费 + 创作者记忆 + 质量记录）。"""
        app_id = str(match.get("app_id") or "").strip()
        if not app_id:
            return None
        try:
            listing = (
                self.db.session.query(PersonaListing)
                .filter(PersonaListing.app_id == UUID(app_id))
                .one_or_none()
            )
        except Exception:
            listing = None
        if listing is None:
            return None

        base = {
            "app_id": app_id,
            "name": match.get("name", ""),
            "description": match.get("description", ""),
            "a2a_card_url": match.get("a2a_card_url", ""),
            "a2a_message_url": match.get("a2a_message_url", ""),
        }
        if listing.status != "published":
            return {**base, "answer": "", "status": "error", "error": "分身未发布"}
        try:
            caller = self.db.session.query(Account).get(caller_account_id)
            if caller is None:
                return {**base, "answer": "", "status": "error", "error": "调用账号不存在"}
            from app.http.module import injector
            from internal.service.persona_runtime_service import PersonaRuntimeService

            result = injector.get(PersonaRuntimeService).invoke(listing.id, caller, query)
            return {
                **base,
                "answer": result.get("answer", ""),
                "status": result.get("status", "success"),
                "error": "",
                "credits_charged": result.get("credits_charged", 0),
                "listing_id": str(listing.id),
            }
        except Exception as exc:
            logger.warning("小钰委派分身失败 listing=%s", listing.id, exc_info=True)
            return {**base, "answer": "", "status": "error", "error": str(exc)}

    def _select_relevant_matches(
        self,
        query: str,
        matches: list[dict[str, Any]],
        limit: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        """从召回候选中筛选真正相关的公开Agent。"""
        if not matches:
            return [], [], "未检索到公共Agent候选"

        normalized_limit = max(1, min(int(limit or 3), 3))
        if len(matches) == 1:
            return matches[:1], [], "仅检索到1个候选公共Agent，直接委派"

        explicit_matches = self._find_explicit_name_matches(query, matches, normalized_limit)
        if explicit_matches:
            explicit_ids = {str(match.get("app_id", "")).strip() for match in explicit_matches}
            filtered_out_matches = [
                match for match in matches if str(match.get("app_id", "")).strip() not in explicit_ids
            ]
            return explicit_matches, filtered_out_matches, "根据用户显式提及的Agent名称完成筛选"

        selected_app_ids, selection_reason = self._select_relevant_agent_ids_with_llm(
            query=query,
            matches=matches,
            limit=normalized_limit,
        )
        selected_id_set = {app_id for app_id in selected_app_ids if app_id}
        selected_matches = [
            match for match in matches
            if str(match.get("app_id", "")).strip() in selected_id_set
        ][:normalized_limit]
        filtered_out_matches = [
            match for match in matches
            if str(match.get("app_id", "")).strip() not in selected_id_set
        ]

        if selected_matches:
            return (
                selected_matches,
                filtered_out_matches,
                selection_reason or "模型已筛选出相关公共Agent",
            )

        return [], matches, selection_reason or "模型未筛选出足够相关的公共Agent"

    def _select_relevant_agent_ids_with_llm(
        self,
        query: str,
        matches: list[dict[str, Any]],
        limit: int,
    ) -> tuple[list[str], str]:
        """使用模型对召回候选做二次相关性判断。"""
        candidate_ids = [
            str(match.get("app_id", "")).strip()
            for match in matches
            if str(match.get("app_id", "")).strip()
        ]
        if not candidate_ids:
            return [], "候选公共Agent缺少有效app_id"

        try:
            # 走公共 AI 功能配置：管理员可在 /admin/public-ai-features 为该路由决策
            # 绑定模型/开关。该决策是"在多个 Agent 间做选择"的平台级路由，不应绕过
            # admin 配置（此前用 load_default_language_model，既不可配也无从观测）。
            # fallback_tier 同为默认档 "2"，与旧行为一致。
            llm = LanguageModelService.get_feature_model("public_agent_router")
            # temperature=0 让路由决策稳定。注意**不能用 hasattr + 直接赋值**：包装代理
            # （RuntimeFallbackLanguageModelProxy）的 __getattr__ 会对配置键返回 None 使
            # hasattr 为 True，但赋值必抛 "object has no field"（实测整条筛选失败）。
            # 代理自己负责下沉到主模型，见 apply_temperature。
            apply_temperature = getattr(llm, "apply_temperature", None)
            if callable(apply_temperature):
                apply_temperature(0)
            elif "temperature" in (getattr(type(llm), "model_fields", {}) or {}):
                try:
                    llm.temperature = 0
                except Exception:  # noqa: BLE001 - 生成参数不生效不应阻断筛选
                    logging.warning("公开Agent路由模型 temperature 设置失败（忽略）", exc_info=True)

            class PublicAgentSelectionOutput(BaseModel):
                """公开Agent筛选输出结构"""

                selected_app_ids: list[str] = Field(
                    default_factory=list,
                    description="真正应该被调用的公共Agent app_id列表；不相关时返回空列表",
                )
                reason: str = Field(
                    default="",
                    description="简短说明筛选原因，强调为什么保留或过滤这些候选",
                )

            @tool("select_public_agents", args_schema=PublicAgentSelectionOutput)
            def select_public_agents(selected_app_ids: list[str], reason: str = "") -> str:
                """从候选公共Agent里选择真正相关且值得委派的Agent。"""
                return reason or "ok"

            system_prompt, human_prompt = self._build_agent_selection_prompt(query, matches, limit)
            messages = [
                SystemMessage(content=system_prompt),
                HumanMessage(content=human_prompt),
            ]

            if hasattr(llm, "bind_tools") and callable(getattr(llm, "bind_tools")):
                response = llm.bind_tools([select_public_agents]).invoke(messages)
                selected_app_ids, reason = self._extract_agent_selection_from_response(
                    response=response,
                    candidate_ids=candidate_ids,
                    limit=limit,
                )
                if selected_app_ids or reason:
                    return selected_app_ids, reason

            response = llm.invoke(messages)
            return self._extract_agent_selection_from_response(
                response=response,
                candidate_ids=candidate_ids,
                limit=limit,
            )
        except Exception as exc:
            logging.exception("公开Agent二次筛选失败: %s", str(exc))
            return [], f"模型筛选失败: {str(exc)}"

    @classmethod
    def _build_agent_selection_prompt(
        cls,
        query: str,
        matches: list[dict[str, Any]],
        limit: int,
    ) -> tuple[str, str]:
        """构建公共Agent二次筛选提示词。"""
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        candidates = [
            {
                "app_id": str(match.get("app_id", "")).strip(),
                "name": str(match.get("name", "")).strip(),
                "description": str(match.get("description", "")).strip(),
                "tags": match.get("tags", []) or [],
                "page_content": str(match.get("page_content", "")).strip(),
            }
            for match in matches
        ]
        system_prompt = SystemPromptLibraryService().get_prompt_or_default(
            "public_agent_router_prompt"
        )
        human_prompt = (
            f"用户问题:\n{query}\n\n"
            f"最多可选择的Agent数量: {limit}\n\n"
            "候选公共Agent列表:\n"
            f"{json.dumps(candidates, ensure_ascii=False, indent=2)}"
        )
        return system_prompt, human_prompt

    @classmethod
    def _extract_agent_selection_from_response(
        cls,
        response: Any,
        candidate_ids: list[str],
        limit: int,
    ) -> tuple[list[str], str]:
        """从模型响应中提取筛选结果。"""
        selected_app_ids, reason = cls._extract_agent_selection_from_tool_calls(
            response=response,
            candidate_ids=candidate_ids,
            limit=limit,
        )
        if selected_app_ids or reason:
            return selected_app_ids, reason

        response_text = cls._extract_model_response_text(response)
        if not response_text:
            return [], ""

        payload = cls._extract_json_object(response_text)
        if not isinstance(payload, dict):
            return [], response_text.strip()

        selected_app_ids = cls._normalize_selected_app_ids(
            payload.get("selected_app_ids", []),
            candidate_ids=candidate_ids,
            limit=limit,
        )
        return selected_app_ids, str(payload.get("reason", "")).strip()

    @classmethod
    def _extract_agent_selection_from_tool_calls(
        cls,
        response: Any,
        candidate_ids: list[str],
        limit: int,
    ) -> tuple[list[str], str]:
        """优先从工具调用结果中提取筛选输出。"""
        tool_calls = getattr(response, "tool_calls", []) or []
        for tool_call in tool_calls:
            if str(tool_call.get("name", "")).strip() != "select_public_agents":
                continue
            args = tool_call.get("args", {}) or {}
            if isinstance(args, str):
                parsed_args = cls._extract_json_object(args)
                args = parsed_args if isinstance(parsed_args, dict) else {}
            if not isinstance(args, dict):
                continue
            selected_app_ids = cls._normalize_selected_app_ids(
                args.get("selected_app_ids", []),
                candidate_ids=candidate_ids,
                limit=limit,
            )
            return selected_app_ids, str(args.get("reason", "")).strip()
        return [], ""

    @classmethod
    def _normalize_selected_app_ids(
        cls,
        selected_app_ids: Any,
        candidate_ids: list[str],
        limit: int,
    ) -> list[str]:
        """规范化并过滤模型返回的 app_id 列表。"""
        candidate_id_set = set(candidate_ids)
        normalized_ids = []
        seen = set()
        for raw_app_id in selected_app_ids if isinstance(selected_app_ids, list) else []:
            app_id = str(raw_app_id or "").strip()
            if not app_id or app_id not in candidate_id_set or app_id in seen:
                continue
            seen.add(app_id)
            normalized_ids.append(app_id)
            if len(normalized_ids) >= limit:
                break
        return normalized_ids

    @classmethod
    def _extract_model_response_text(cls, response: Any) -> str:
        """从模型响应中提取纯文本。"""
        if isinstance(response, str):
            return response.strip()

        content = getattr(response, "content", "")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            text_fragments = []
            for item in content:
                if isinstance(item, str):
                    text_fragments.append(item)
                    continue
                if not isinstance(item, dict):
                    continue
                text = str(item.get("text", "")).strip()
                if text:
                    text_fragments.append(text)
            return "\n".join(text_fragments).strip()
        return str(content).strip()

    @classmethod
    def _extract_json_object(cls, text: str) -> dict[str, Any] | None:
        """从文本中提取第一个JSON对象。"""
        normalized_text = str(text or "").strip()
        if not normalized_text:
            return None

        for candidate in (normalized_text, cls._strip_markdown_code_fence(normalized_text)):
            try:
                payload = json.loads(candidate)
            except Exception:
                payload = None
            if isinstance(payload, dict):
                return payload

        match = re.search(r"\{[\s\S]*\}", normalized_text)
        if not match:
            return None
        try:
            payload = json.loads(match.group(0))
        except Exception:
            return None
        return payload if isinstance(payload, dict) else None

    @classmethod
    def _strip_markdown_code_fence(cls, text: str) -> str:
        """移除包裹JSON的Markdown代码块围栏。"""
        normalized_text = str(text or "").strip()
        if normalized_text.startswith("```") and normalized_text.endswith("```"):
            lines = normalized_text.splitlines()
            if len(lines) >= 3:
                return "\n".join(lines[1:-1]).strip()
        return normalized_text

    @classmethod
    def _find_explicit_name_matches(
        cls,
        query: str,
        matches: list[dict[str, Any]],
        limit: int,
    ) -> list[dict[str, Any]]:
        """优先处理用户显式点名的公共Agent。"""
        normalized_query = cls._normalize_text_for_match(query)
        if not normalized_query:
            return []

        selected_matches = []
        for match in matches:
            name = str(match.get("name", "")).strip()
            normalized_name = cls._normalize_text_for_match(name)
            if not normalized_name:
                continue
            if normalized_name not in normalized_query:
                continue
            selected_matches.append(match)
            if len(selected_matches) >= limit:
                break
        return selected_matches

    @classmethod
    def _normalize_text_for_match(cls, text: str) -> str:
        """归一化文本，便于做显式名称匹配。"""
        return re.sub(r"[\s\-_`~!@#$%^&*()+={}\[\]|\\:;\"'<>,.?/，。！？、；：（）【】《》“”‘’]+", "", str(text or "")).lower()

    def get_agent_card(self, app_id: UUID | str) -> dict[str, Any]:
        """返回公开Agent的A2A Agent Card。"""
        app = self._get_public_app(app_id)
        app_config = call_config_loader(
            self.app_config_service.get_app_config,
            app,
            persist_changes=False,
        )
        message_url = self.public_agent_registry_service.build_agent_message_url(app.id)
        card_url = self.public_agent_registry_service.build_agent_card_url(app.id)

        return {
            "name": app.name,
            "description": app.description,
            "version": "1.0",
            "protocolVersion": "1.0",
            "defaultInputModes": ["text/plain"],
            "defaultOutputModes": ["text/plain", "image/*", "application/octet-stream"],
            "capabilities": {
                "streaming": False,
                "pushNotifications": False,
                "stateTransitionHistory": False,
            },
            "supportedInterfaces": [
                {
                    "url": message_url,
                    "protocolBinding": "HTTP+JSON/REST",
                    "protocolVersion": "1.0",
                }
            ],
            "skills": [
                {
                    "id": str(app.id),
                    "name": app.name,
                    "description": app.description or app_config.get("opening_statement", ""),
                    "tags": getattr(app, "tags", []) or [],
                    "examples": app_config.get("opening_questions", [])[:3],
                    "inputModes": ["text/plain"],
                    "outputModes": ["text/plain", "image/*", "application/octet-stream"],
                }
            ],
            "a2aCardUrl": card_url,
            "a2aMessageUrl": message_url,
        }

    def send_message(
        self,
        app_id: UUID | str,
        payload: dict[str, Any] | None,
        flask_app: Any | None = None,
    ) -> dict[str, Any]:
        """以A2A消息格式调用指定公开Agent。"""
        app = self._get_public_app(app_id)
        request_payload = payload or {}
        image_urls = self._extract_image_urls_from_payload(request_payload)
        if image_urls:
            raise ValidateErrorException(
                "当前公共应用预览链路暂不支持图片输入，请移除图片后重试",
                data={
                    "capabilities": {
                        "image_input": {
                            "enabled": False,
                            "reason_code": "PUBLIC_A2A_IMAGE_INPUT_UNSUPPORTED",
                            "message": "当前公共应用预览链路暂不支持图片输入",
                        }
                    }
                },
                reason_code="PUBLIC_A2A_IMAGE_INPUT_UNSUPPORTED",
            )
        query = self._extract_query_from_payload(request_payload)
        if not query:
            raise ValidateErrorException("A2A消息中缺少可用的文本内容")

        context_id = (
            str(request_payload.get("contextId", "")).strip()
            or str(request_payload.get("context_id", "")).strip()
            or str(app.id)
        )
        agent_result = self._invoke_public_agent(app, query, flask_app=flask_app)
        output_payload = build_output_payload(agent_result.answer, getattr(agent_result, "agent_thoughts", []) or [])

        return {
            "contextId": context_id,
            "message": {
                "role": "agent",
                "parts": output_payload["answer_parts"],
            },
            "artifacts": output_payload["artifacts"],
            "metadata": {
                "app_id": str(app.id),
                "status": agent_result.status,
                "error": agent_result.error,
                "capabilities": {
                    "image_input": {
                        "enabled": False,
                        "reason_code": "PUBLIC_A2A_IMAGE_INPUT_UNSUPPORTED",
                    }
                },
            },
        }

    def stream_message(
        self,
        app_id: UUID | str,
        payload: dict[str, Any] | None,
        flask_app: Any | None = None,
    ) -> Generator[str, None, None]:
        """以A2A消息格式流式调用指定公开Agent。"""
        app = self._get_public_app(app_id)
        request_payload = payload or {}
        image_urls = self._extract_image_urls_from_payload(request_payload)
        if image_urls:
            raise ValidateErrorException(
                "当前公共应用预览链路暂不支持图片输入，请移除图片后重试",
                data={
                    "capabilities": {
                        "image_input": {
                            "enabled": False,
                            "reason_code": "PUBLIC_A2A_IMAGE_INPUT_UNSUPPORTED",
                            "message": "当前公共应用预览链路暂不支持图片输入",
                        }
                    }
                },
                reason_code="PUBLIC_A2A_IMAGE_INPUT_UNSUPPORTED",
            )
        query = self._extract_query_from_payload(request_payload)
        if not query:
            raise ValidateErrorException("A2A消息中缺少可用的文本内容")

        context_id = (
            str(request_payload.get("contextId", "")).strip()
            or str(request_payload.get("context_id", "")).strip()
            or ""
        )
        runtime_context = request_payload.get("runtimeContext")
        if runtime_context is None and "runtime_context" in request_payload:
            runtime_context = request_payload.get("runtime_context")
        yield from self._stream_public_agent_events(
            app=app,
            query=query,
            context_id=context_id,
            flask_app=flask_app,
            request_payload=request_payload,
            runtime_context=runtime_context,
        )

    def _stream_public_agent_events(
        self,
        app: App,
        query: str,
        context_id: str,
        request_payload: dict[str, Any],
        flask_app: Any | None = None,
        runtime_context: dict[str, Any] | None = None,
    ) -> Generator[str, None, None]:
        """流式输出公开Agent事件。"""
        app_config = self.app_config_service.get_app_config(app)
        if hasattr(self.language_model_service, "resolve_runtime_language_model"):
            model_resolution = self.language_model_service.resolve_runtime_language_model(
                app_config.get("model_config", {}),
                image_urls=[],
                entrypoint=LanguageModelService.ENTRYPOINT_PUBLIC_A2A,
                allow_image_input=False,
            )
            llm = model_resolution.llm
        else:
            llm = self.language_model_service.load_language_model(app_config.get("model_config", {}))
        owner_account = SimpleNamespace(id=app.account_id)
        tools = self.app_runtime_service.build_runtime_tools(
            app.id,
            owner_account,
            app_config,
            flask_app=flask_app,
            runtime_context=runtime_context,
        )
        agent = self.app_runtime_service.create_runtime_agent(
            llm,
            owner_account,
            app_config,
            tools,
            flask_app=flask_app,
        )
        agent = self.app_runtime_service.create_runtime_agent(
            llm,
            owner_account,
            app_config,
            tools,
            flask_app=flask_app,
        )
        conversation = self._resolve_public_conversation(app, context_id)
        message = self.create(
            Message,
            app_id=app.id,
            conversation_id=conversation.id,
            invoke_from=InvokeFrom.SERVICE_API.value,
            created_by=app.account_id,
            query=query,
            image_urls=[],
            status=MessageStatus.NORMAL.value,
        )
        conversation_id = str(conversation.id)
        message_id = str(message.id)
        task_id = conversation_id
        cancel_token = CancelToken()
        self.register_cancel_token(task_id, cancel_token)
        cancelled = False
        agent_thoughts: dict[str, Any] = {}

        from internal.service.context_segment_service import ContextSegmentService

        try:
            long_term_memory = ContextSegmentService(db=self.db).latest_summary(
                conversation.id
            )
        except Exception:
            logger.debug("读取会话摘要失败（A2A 降级为空）", exc_info=True)
            long_term_memory = ""
        try:
            for agent_thought in agent.stream({
                "messages": [llm.convert_to_human_message(query, [])],
                "history": [],
                "long_term_memory": long_term_memory,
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
                    "conversation_id": conversation_id,
                    "message_id": message_id,
                    "task_id": task_id,
                }
                yield f"event: {agent_thought.event.value}\ndata:{json.dumps(data, ensure_ascii=False)}\n\n"
                if cancel_token.is_cancelled():
                    cancelled = True
                    break
        finally:
            with self._cancel_lock:
                self._cancel_tokens.pop(task_id, None)

        self._save_public_agent_thoughts(
            app=app,
            conversation=conversation,
            message=message,
            agent_thoughts=list(agent_thoughts.values()),
        )
        if cancelled:
            if not (message.answer or "").strip():
                self.update(message, answer=_PUBLIC_A2A_STOPPED_ANSWER)
            self.update(message, status=MessageStatus.STOP.value)
            yield (
                f"event: {QueueEvent.AGENT_END.value}\n"
                f"data:{json.dumps({'id': str(message.id), 'conversation_id': conversation_id, 'message_id': message_id, 'task_id': task_id}, ensure_ascii=False)}\n\n"
            )

        if conversation.name == "New Conversation" and self.conversation_service is not None:
            try:
                generated_name = self.conversation_service.generate_conversation_name(query)
                self.update(conversation, name=generated_name)
            except Exception as exc:
                logging.exception(
                    f"生成公开会话名称失败: conversation_id={conversation.id}, error={exc}"
                )

    def register_cancel_token(self, task_id: str, cancel_token: CancelToken) -> None:
        """注册 A2A 任务取消令牌，供 tasks/cancel 与公共预览 stop 调用。"""
        with self._cancel_lock:
            self._cancel_tokens[str(task_id)] = cancel_token

    def cancel_task(self, task_id: str) -> bool:
        """取消正在运行的公共 A2A 任务，返回是否命中取消令牌。"""
        with self._cancel_lock:
            token = self._cancel_tokens.pop(str(task_id), None)
        if token is None:
            return False
        try:
            token.cancel()
        except Exception:
            logger.warning("取消公共 A2A 任务失败: %s", task_id, exc_info=True)
            return False
        return True

    def _invoke_public_agent(
        self,
        app: App,
        query: str,
        flask_app: Any | None = None,
        runtime_context: dict[str, Any] | None = None,
    ):
        """以内存方式调用公开Agent，不落库。"""
        app_config = self.app_config_service.get_app_config(app)
        if hasattr(self.language_model_service, "resolve_runtime_language_model"):
            model_resolution = self.language_model_service.resolve_runtime_language_model(
                app_config.get("model_config", {}),
                image_urls=[],
                entrypoint=LanguageModelService.ENTRYPOINT_PUBLIC_A2A,
                allow_image_input=False,
            )
            llm = model_resolution.llm
        else:
            llm = self.language_model_service.load_language_model(app_config.get("model_config", {}))
        owner_account = SimpleNamespace(id=app.account_id)
        tools = self.app_runtime_service.build_runtime_tools(
            app.id,
            owner_account,
            app_config,
            flask_app=flask_app,
            runtime_context=runtime_context,
        )
        agent = self.app_runtime_service.create_runtime_agent(
            llm,
            owner_account,
            app_config,
            tools,
            flask_app=flask_app,
        )
        agent = self.app_runtime_service.create_runtime_agent(
            llm,
            owner_account,
            app_config,
            tools,
            flask_app=flask_app,
        )
        return agent.invoke(
            {
                "messages": [llm.convert_to_human_message(query, [])],
                "history": [],
                "long_term_memory": "",
            }
        )

    def _resolve_public_conversation(self, app: App, context_id: str) -> Conversation:
        """获取或创建公开广场会话。"""
        conversation: Conversation | None = None
        normalized_context_id = str(context_id or "").strip()
        owner_id = app.account_id
        if normalized_context_id:
            try:
                conversation = self.db.session.query(Conversation).filter(
                    Conversation.id == UUID(normalized_context_id),
                    Conversation.app_id == app.id,
                    Conversation.invoke_from == InvokeFrom.SERVICE_API.value,
                    Conversation.created_by == owner_id,
                    Conversation.is_deleted == False,
                ).one_or_none()
            except Exception:
                conversation = None

        if conversation:
            return conversation

        return self.create(
            Conversation,
            app_id=app.id,
            name="New Conversation",
            invoke_from=InvokeFrom.SERVICE_API.value,
            created_by=owner_id,
        )

    def _save_public_agent_thoughts(
        self,
        app: App,
        conversation: Conversation,
        message: Message,
        agent_thoughts: list[Any],
    ) -> None:
        """把公开广场消息写入现有历史表。"""
        position = 0
        usage_summary = summarize_agent_thoughts(agent_thoughts)
        for agent_thought in agent_thoughts:
            if agent_thought.event in [
                QueueEvent.LONG_TERM_MEMORY_RECALL.value,
                QueueEvent.AGENT_THOUGHT.value,
                QueueEvent.AGENT_MESSAGE.value,
                QueueEvent.AGENT_ACTION.value,
                QueueEvent.AGENT_PROGRESS.value,
                QueueEvent.DATASET_RETRIEVAL.value,
                QueueEvent.DEEP_THINKING.value,
                QueueEvent.DEEP_STEP.value,
                QueueEvent.DEEP_COMPLETE.value,
                QueueEvent.DEEP_ARTIFACT_CREATED.value,
            ]:
                position += 1
                self.create(
                    MessageAgentThought,
                    app_id=app.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    invoke_from=InvokeFrom.SERVICE_API.value,
                    created_by=app.account_id,
                    position=position,
                    event=agent_thought.event,
                    thought=agent_thought.thought,
                    observation=agent_thought.observation,
                    tool=agent_thought.tool,
                    tool_input=agent_thought.tool_input,
                    message=agent_thought.message,
                    message_token_count=agent_thought.message_token_count,
                    message_unit_price=agent_thought.message_unit_price,
                    message_price_unit=agent_thought.message_price_unit,
                    answer=agent_thought.answer,
                    answer_token_count=agent_thought.answer_token_count,
                    answer_unit_price=agent_thought.answer_unit_price,
                    answer_price_unit=agent_thought.answer_price_unit,
                    total_token_count=agent_thought.total_token_count,
                    total_price=agent_thought.total_price,
                    latency=agent_thought.latency,
                )
            if agent_thought.event == QueueEvent.AGENT_MESSAGE.value:
                self.update(
                    message,
                    message=agent_thought.message,
                    message_token_count=agent_thought.message_token_count,
                    message_unit_price=agent_thought.message_unit_price,
                    message_price_unit=agent_thought.message_price_unit,
                    answer=agent_thought.answer,
                    answer_token_count=agent_thought.answer_token_count,
                    answer_unit_price=agent_thought.answer_unit_price,
                    answer_price_unit=agent_thought.answer_price_unit,
                    total_token_count=usage_summary.total_token_count,
                    total_price=usage_summary.total_price,
                    latency=usage_summary.latency,
                )
            if agent_thought.event in [QueueEvent.TIMEOUT.value, QueueEvent.STOP.value, QueueEvent.ERROR.value]:
                self.update(message, status=agent_thought.event, error=agent_thought.observation)
                break

    def list_public_app_conversation_messages(self, app_id: UUID | str, conversation_id: UUID | str) -> list[dict[str, Any]]:
        """读取公开广场会话消息。"""
        app = self._get_public_app(app_id)
        conversation_uuid = UUID(str(conversation_id))
        conversation = self.db.session.query(Conversation).filter(
            Conversation.id == conversation_uuid,
            Conversation.app_id == app.id,
            Conversation.invoke_from == InvokeFrom.SERVICE_API.value,
            Conversation.created_by == app.account_id,
            Conversation.is_deleted == False,
        ).one_or_none()
        if not conversation:
            return []
        messages = self.db.session.query(Message).filter(
            Message.conversation_id == conversation.id,
            Message.app_id == app.id,
            Message.status.in_([MessageStatus.NORMAL.value, MessageStatus.STOP.value]),
            Message.is_deleted == False,
        ).options(selectinload(Message.agent_thoughts)).order_by(desc(Message.created_at)).all()
        return [
            {
                "id": str(message.id),
                "conversation_id": str(message.conversation_id),
                "query": message.query,
                "image_urls": message.image_urls or [],
                "input_parts": build_input_parts(message.query, message.image_urls or []),
                "answer": message.answer,
                **build_output_payload(message.answer, getattr(message, "agent_thoughts", []) or []),
                "total_token_count": message.total_token_count,
                "latency": message.latency,
                "suggested_questions": message.suggested_questions or [],
            }
            for message in messages
        ]

    def get_latest_public_app_conversation_id(self, app_id: UUID | str) -> str:
        """获取公开应用最近一次会话ID。"""
        app = self._get_public_app(app_id)
        conversation = self.db.session.query(Conversation).filter(
            Conversation.app_id == app.id,
            Conversation.invoke_from == InvokeFrom.SERVICE_API.value,
            Conversation.created_by == app.account_id,
            Conversation.is_deleted == False,
        ).order_by(desc(Conversation.updated_at)).first()
        return str(conversation.id) if conversation else ""

    def _get_public_app(self, app_id: UUID | str) -> App:
        """获取已发布且公开的应用。"""
        try:
            app_uuid = UUID(str(app_id))
        except Exception as exc:
            raise NotFoundException("公共Agent不存在") from exc

        app = self.db.session.query(App).filter(
            App.id == app_uuid,
            App.status == AppStatus.PUBLISHED.value,
            App.is_public == True,
        ).one_or_none()
        if not app:
            raise NotFoundException("公共Agent不存在或未公开")
        # 分身必须走 PersonaRuntimeService（计费/创作者记忆/质量）；对公共 A2A
        # 直连路径 fail-closed，避免绕过计费或把创作者私有上下文暴露给外部调用。
        persona = (
            self.db.session.query(PersonaListing)
            .filter(PersonaListing.app_id == app.id)
            .one_or_none()
        )
        if persona is not None:
            raise ValidateErrorException("分身请通过分身入口调用")
        return app

    @classmethod
    def _extract_query_from_payload(cls, payload: dict[str, Any]) -> str:
        """从A2A payload中提取用户问题。"""
        direct_query = str(payload.get("query", "")).strip()
        if direct_query:
            return direct_query

        message = payload.get("message", {})
        if not isinstance(message, dict):
            return ""

        parts = message.get("parts", [])
        if not isinstance(parts, list):
            return ""

        for part in parts:
            if not isinstance(part, dict):
                continue
            if str(part.get("type", "")).strip() != "text":
                continue
            text = str(part.get("text", "")).strip()
            if text:
                return text

        return ""

    @classmethod
    def _extract_image_urls_from_payload(cls, payload: dict[str, Any]) -> list[str]:
        """从 A2A payload 中提取图片 URL。"""
        direct_image_urls = payload.get("image_urls", [])
        if isinstance(direct_image_urls, list):
            normalized_direct_urls = [
                str(item or "").strip()
                for item in direct_image_urls
                if str(item or "").strip()
            ]
            if normalized_direct_urls:
                return normalized_direct_urls

        message = payload.get("message", {})
        if not isinstance(message, dict):
            return []

        parts = message.get("parts", [])
        if not isinstance(parts, list):
            return []

        image_urls: list[str] = []
        for part in parts:
            if not isinstance(part, dict):
                continue

            part_type = str(part.get("type", "")).strip()
            if part_type not in {"image", "image_url"}:
                continue

            direct_url = str(part.get("url", "")).strip()
            if direct_url:
                image_urls.append(direct_url)
                continue

            nested_image_url = part.get("image_url", {})
            if not isinstance(nested_image_url, dict):
                continue

            nested_url = str(nested_image_url.get("url", "")).strip()
            if nested_url:
                image_urls.append(nested_url)

        return image_urls

    @classmethod
    def _extract_answer_text(cls, response: dict[str, Any]) -> str:
        """从A2A响应中提取文本答案。"""
        message = response.get("message", {})
        if not isinstance(message, dict):
            return ""
        parts = message.get("parts", [])
        if not isinstance(parts, list):
            return ""
        for part in parts:
            if not isinstance(part, dict):
                continue
            if str(part.get("type", "")).strip() != "text":
                continue
            text = str(part.get("text", "")).strip()
            if text:
                return text
        return ""
