from collections import OrderedDict
from datetime import UTC, datetime
import json
import logging
import math
import re
from dataclasses import dataclass
from threading import RLock
from typing import Any, ClassVar
from uuid import UUID, uuid4
from internal.context import current_app
from injector import inject
from langchain_core.prompts import ChatPromptTemplate
from internal.entity.assistant_agent_entity import ASSISTANT_AGENT_DISPLAY_NAME
from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import selectinload
from internal.entity.conversation_entity import (
    ConversationInfo,
    SuggestedQuestions, InvokeFrom, MessageStatus,
)
from internal.entity.execution_target_entity import ExecutionTarget
from internal.lib.helper import datetime_to_timestamp
from internal.lib.runtime_context import to_thread_in_app_context
from pkg.paginator import Paginator
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .credit_service import CreditService
from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.core.agent.usage_utils import (
    summarize_agent_thoughts,
    charge_for_feature,
    get_openai_callback,
    _UsageTrackingHandler,
)
from internal.extension.async_database_extension import async_db
from internal.model import (
    App,
    Conversation,
    DesktopDevice,
    Message,
    MessageAgentThought,
    Account,
    ScheduleTask,
    ScheduleTaskRun,
)
from internal.model.billing import CreditTransaction
from internal.schema.conversation_schema import GetConversationMessagesWithPageReq
from internal.exception import NotFoundException, ValidateErrorException
from internal.service.system_prompt_library_service import SystemPromptLibraryService

logger = logging.getLogger(__name__)


# 会话执行中标记的 Redis 键前缀（值为占位 "1"，TTL 见写入方）。
# 单一权威：写入/清除在 assistant_agent_service.chat()，读取在 recent 的批量判定。
from internal.service.conversation_running import CONVERSATION_RUNNING_KEY_PREFIX  # noqa: E402


def _is_partial_progress_thought(agent_thought: AgentThought) -> bool:
    """增量进度帧（payload.partial=True）：只服务实时 SSE，**不落库**。

    长命令（npm install 等）的 stdout/stderr 中间态会以同一 event_id 高频更新，
    逐条落库会让一次执行产生成百上千行进度记录；终态事件仍会完整落库（含最终
    输出预览），刷新页面看到的是终态，实时过程由 SSE 负责。
    """
    if agent_thought.event != QueueEvent.AGENT_PROGRESS.value:
        return False
    progress = (
        agent_thought.tool_input.get("progress")
        if isinstance(agent_thought.tool_input, dict)
        else None
    )
    return bool(isinstance(progress, dict) and progress.get("partial"))


def _merge_streaming_message_thoughts(
    agent_thoughts: list[AgentThought],
) -> list[AgentThought]:
    """同一 id 的流式 AGENT_MESSAGE 分块合并为一条（落库专用）。

    流式回答的每个 token chunk 都是一条 AGENT_MESSAGE，且每条都携带**完整 messages
    JSONB**。逐条落库 = 数百次「带大 JSONB 的单条 commit」（实测 438 条 chunk ≈ 39s
    流末尾延迟，前端表现为「回答已完整却一直停在回答中」）。

    前端实时流本就是按 ``id + event`` upsert 合并（见 chat-stream.ts 的 upsertThought），
    落库合并后历史回放与实时一致：每轮 LLM 输出 = 一条「回复」步骤，answer 为拼接全文。

    非 AGENT_MESSAGE 事件、以及无 id 的事件原样保留（顺序不变）。
    """
    merged: list[AgentThought] = []
    position_by_id: dict[str, int] = {}
    for thought in agent_thoughts:
        event = str(getattr(thought.event, "value", thought.event) or "")
        thought_id = str(getattr(thought, "id", "") or "")
        if event != QueueEvent.AGENT_MESSAGE.value or not thought_id:
            merged.append(thought)
            continue
        existing = position_by_id.get(thought_id)
        if existing is None:
            position_by_id[thought_id] = len(merged)
            merged.append(thought)
            continue
        previous = merged[existing]
        merged[existing] = previous.model_copy(update={
            "answer": f"{previous.answer or ''}{thought.answer or ''}",
            "thought": f"{previous.thought or ''}{thought.thought or ''}",
            # messages JSONB 只保留最后一条（chunk 之间只有累积差异，取末条即完整上下文）
            "message": thought.message or previous.message,
            "message_token_count": thought.message_token_count,
            "message_unit_price": thought.message_unit_price,
            "message_price_unit": thought.message_price_unit,
            "answer_token_count": thought.answer_token_count,
            "answer_unit_price": thought.answer_unit_price,
            "answer_price_unit": thought.answer_price_unit,
            "total_token_count": thought.total_token_count,
            "total_price": thought.total_price,
            "latency": thought.latency or previous.latency,
        })
    return merged


def _schedule_business_timezone():
    """定时任务会话的日期分组时区：与**调度时区同源**。

    直接复用 `schedule_task_service._app_timezone()`（admin
    `runtime_limits.app_timezone` → env → 默认），不另建一套时区解析 ——
    任务按该时区触发，日期分组必须用同一时区，否则晚间执行会被划到前一天。
    """
    from internal.service.schedule_task_service import _app_timezone

    return _app_timezone()


def _business_date_key(moment, tz) -> str:
    """UTC naive（系统存储语义）→ 业务时区日期键 ``YYYY-MM-DD``。"""
    if moment is None:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(tz).strftime("%Y-%m-%d")


# 会话标题哨兵值：后端创建时写入的默认名（英文）与模型失败兜底（中文）。
CONVERSATION_NAME_SENTINELS = frozenset({"", "New Conversation", "新的会话"})


def build_structured_conversation_title(query: str, limit: int = 48) -> str:
    """结构化会话标题：用户首条消息清洗后的短标题（不依赖模型）。

    标题是用户口头指代的「索引」，必须在**消息落库的第一时间**就可读、可检索：
    - 去掉代码块 / HTML 标签 / 多余空白与首尾符号；
    - 截断到 ``limit`` 字（超长省略号），保留用户原语言；
    - 清洗后为空返回空串（调用方保留哨兵，不写空标题）。
    """
    text = str(query or "")
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"<[^>]{1,200}>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = text.strip(" \t\r\n\"'“”‘’`#*-_>·.,，。!！?？;；:：")
    if not text:
        return ""
    if len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def build_conversation_name_input(query: str, answer_preview: str = "") -> str:
    """会话命名输入：首条 query + 首轮回答摘要（有界）。

    标题是可被用户口头指代的「索引」：「上次那个秋日穿搭视频」要能命中标题。
    只喂首条 query 时，开场白（「帮我看看这个」）会生成无指代性的标题；把回答
    要点一起喂进去，标题更容易带上对象与结果。摘要截断 300 字，避免把整轮回答
    塞进命名请求。
    """
    base = str(query or "").strip()
    answer = str(answer_preview or "").strip()
    if not answer:
        return base
    return f"{base}\n\n[助手首轮回答摘要]\n{answer[:300]}"


@inject
@dataclass
class ConversationService(BaseService):
    """会话服务"""
    db: SQLAlchemy
    credit_service: CreditService | None = None
    # 会话主题生成结果缓存：仅在最近query变化时才重新调用模型，避免重复消耗token
    _conversation_name_cache_lock: ClassVar[RLock] = RLock()
    _conversation_name_cache: ClassVar[OrderedDict[str, tuple[str, str]]] = OrderedDict()
    _conversation_name_cache_limit: ClassVar[int] = 1024

    @staticmethod
    def _normalize_paginated_ids(paginated_items: list[Any]) -> list[Any]:
        """提取分页结果中的主键值，兼容 SQLAlchemy Row/tuple 标量结果。"""
        normalized_ids = []
        for item in paginated_items:
            if isinstance(item, UUID):
                normalized_ids.append(item)
                continue

            mapping = getattr(item, "_mapping", None)
            if mapping:
                normalized_ids.append(next(iter(mapping.values()), None))
                continue

            if isinstance(item, (tuple, list)):
                normalized_ids.append(item[0] if item else None)
                continue

            normalized_ids.append(item)

        return [item for item in normalized_ids if item is not None]

    @staticmethod
    def _request_field(req: Any, name: str, default: Any = None) -> Any:
        """读取请求字段值：兼容 WTForms 字段（.data）与 SimpleNamespace。"""
        value = getattr(req, name, default)
        return getattr(value, "data", value)

    @classmethod
    def _normalize_page_request(
        cls,
        req: Any,
        *,
        default_page_size: int = 20,
        max_page_size: int = 50,
    ) -> tuple[int, int]:
        """统一分页口径（与路由共用 `normalize_pagination`）。"""
        from internal.schema.conversation_schema import normalize_pagination

        try:
            return normalize_pagination(
                cls._request_field(req, "current_page", 1),
                cls._request_field(req, "page_size", default_page_size),
                default_page_size=default_page_size,
                max_page_size=max_page_size,
            )
        except ValueError as exc:
            raise ValidateErrorException(str(exc))

    @staticmethod
    def _normalize_created_at_cursor(value: Any) -> datetime:
        """把秒级时间戳转成 **naive UTC**（与 message.created_at 列类型一致）。

        历史缺陷：`datetime.fromtimestamp(ts, UTC)` 产出 aware datetime，asyncpg
        与 `timestamp without time zone` 比较会抛
        `can't subtract offset-naive and offset-aware datetimes` → 游标分页必 500。
        """
        try:
            timestamp = int(value)
        except (TypeError, ValueError):
            raise ValidateErrorException("created_at 必须为整数时间戳")
        if timestamp < 0:
            raise ValidateErrorException("created_at 不能为负数")
        try:
            return datetime.fromtimestamp(timestamp, UTC).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            raise ValidateErrorException("created_at 时间戳超出支持范围")

    @staticmethod
    def _normalize_last_id(value: Any) -> UUID | None:
        """解析消息游标 id；空值表示未传游标。"""
        if value in (None, ""):
            return None
        if isinstance(value, UUID):
            return value
        try:
            return UUID(str(value))
        except (TypeError, ValueError):
            raise ValidateErrorException("last_id 必须为合法的消息 id")

    @staticmethod
    def _last_id_filter(last_id: UUID, cursor_created_at: datetime):
        """keyset 游标：返回**早于** last_id 所指消息的历史消息。

        方向固定为「更旧」（与倒序列表一致）：先比 created_at，再以 id 做同秒兜底，
        避免同秒多条消息在翻页时重复或遗漏。
        """
        return or_(
            Message.created_at < cursor_created_at,
            and_(
                Message.created_at == cursor_created_at,
                Message.id < last_id,
            ),
        )

    @classmethod
    def _normalize_conversation_name_query(cls, query: str) -> str:
        """规范化会话命名query，保证缓存键稳定"""
        normalized_query = (query or "").replace("\n", " ")
        if len(normalized_query) > 2000:
            normalized_query = (
                normalized_query[:300]
                + "...[TRUNCATED]..."
                + normalized_query[-300:]
            )
        return normalized_query

    @classmethod
    def _get_cached_conversation_name(
            cls,
            conversation_id: UUID,
            normalized_query: str,
    ) -> str | None:
        """从进程内临时缓存中获取会话主题名称"""
        conversation_cache_key = str(conversation_id)
        with cls._conversation_name_cache_lock:
            cached_data = cls._conversation_name_cache.get(conversation_cache_key)
            if not cached_data:
                return None
            cached_query, cached_name = cached_data
            if cached_query != normalized_query:
                return None
            cls._conversation_name_cache.move_to_end(conversation_cache_key)
            return cached_name

    @classmethod
    def _set_cached_conversation_name(
            cls,
            conversation_id: UUID,
            normalized_query: str,
            conversation_name: str,
    ) -> None:
        """写入会话主题名称缓存，并控制缓存大小"""
        conversation_cache_key = str(conversation_id)
        with cls._conversation_name_cache_lock:
            cls._conversation_name_cache[conversation_cache_key] = (
                normalized_query,
                conversation_name,
            )
            cls._conversation_name_cache.move_to_end(conversation_cache_key)
            while len(cls._conversation_name_cache) > cls._conversation_name_cache_limit:
                cls._conversation_name_cache.popitem(last=False)

    @classmethod
    def _clear_cached_conversation_name(cls, conversation_id: UUID) -> None:
        """清理指定会话的缓存，避免删除会话后仍占用内存"""
        with cls._conversation_name_cache_lock:
            cls._conversation_name_cache.pop(str(conversation_id), None)

    @classmethod
    def _get_credit_service(cls):
        """从依赖注入器获取 CreditService 实例，获取失败返回 None。"""
        try:
            from app.http.module import injector
            return injector.get(CreditService)
        except Exception:
            return None

    @classmethod
    def _load_summary_llm(cls):
        """加载摘要任务用的 LLM，统一走数据库配置 + compatible_api 分发。"""
        from app.http.module import injector
        from internal.service.language_model_service import LanguageModelService
        return LanguageModelService.get_feature_model("conversation_summary")

    @classmethod
    def generate_conversation_name(
        cls,
        query: str,
        account_id: UUID | None = None,
        *,
        answer_preview: str = "",
    ) -> str:
        """根据 query（+ 首轮回答摘要）生成会话名，语言与用户输入保持一致。

        为什么要带回答摘要：只喂首条 query 时，像「帮我看看这个」这类开场白
        会得到无指代性的标题，导致「上次那个视频」检索不到。把首轮回答要点
        一起喂进去，标题更容易包含对象与结果（如「合同总结」「秋日穿搭视频」），
        这是主页指代路由精确度的基础。
        """
        # 1.创建prompt
        prompt = ChatPromptTemplate.from_messages([
            ("system", SystemPromptLibraryService().get_prompt_or_default("conversation_name_template")),
            ("human", "{query}")
        ])

        # 2.通过动态模型注册表加载模型（带 API key 注入），避免硬编码静态配置导致 401
        llm = cls._load_summary_llm()
        from internal.lib.structured_output import with_structured_output_fallback
        structured_llm = with_structured_output_fallback(llm, ConversationInfo)

        # 3.构建链应用
        chain = prompt | structured_llm

        # 4.提取并整理输入，截取长度过长的部分；并脱敏邮箱/密码等敏感信息，
        #    避免会话标题成为 PII 泄漏点（侧边栏标题对全站可见）。
        #    answer_preview 同样脱敏：模型可能复述用户提供的手机号/邮箱。
        from internal.security.text_redaction import redact_sensitive_text

        original_query = str(query or "")
        query = redact_sensitive_text(cls._normalize_conversation_name_query(query))
        answer_preview = redact_sensitive_text(str(answer_preview or "").strip())
        naming_input = build_conversation_name_input(query, answer_preview)
        structured_fallback = build_structured_conversation_title(original_query) or "新的会话"

        # 5.调用链并获取会话信息，同时捕获 token 用量用于计费
        invoke_input = {"query": naming_input}
        try:
            if get_openai_callback is not None:
                with get_openai_callback() as cb:
                    conversation_info = chain.invoke(invoke_input)
                token_count = cb.total_tokens
            else:
                handler = _UsageTrackingHandler()
                conversation_info = chain.invoke(invoke_input, config={"callbacks": [handler]})
                token_count = handler.total_tokens
        except Exception:
            logging.warning("生成会话名称失败，使用首条消息结构化标题", exc_info=True)
            return structured_fallback

        # 6.计费（失败不影响主流程）
        if account_id is not None:
            charge_for_feature(cls._get_credit_service(), account_id, "conversation_summary", token_count)

        # 7.提取会话名称
        name = "新的会话"
        try:
            if conversation_info and hasattr(conversation_info, "subject"):
                name = conversation_info.subject
        except Exception as e:
            logging.exception(f"提取会话名称出错, conversation_info: {conversation_info}, 错误信息: {str(e)}")
        name = redact_sensitive_text(str(name or "")).strip() or structured_fallback
        if len(name) > 120:
            name = name[:120] + "..."

        return name

    @classmethod
    def _parse_suggested_questions(cls, response) -> list[str]:
        """从普通文本或对象响应中解析建议问题列表。"""
        questions: list[str] = []
        if response is None:
            return questions

        if isinstance(response, dict):
            raw = response.get("questions") or response.get("content") or ""
        elif isinstance(response, str):
            raw = response
        else:
            raw = getattr(response, "content", "") or str(response)

        if isinstance(raw, list):
            questions = [str(item).strip() for item in raw if str(item).strip()]
        elif isinstance(raw, str):
            text = raw.strip()
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
            match = re.search(r"\[.*\]", text, re.S)
            if match:
                try:
                    parsed = json.loads(match.group(0))
                    if isinstance(parsed, list):
                        questions = [str(item).strip() for item in parsed if str(item).strip()]
                except Exception:
                    questions = []
            if not questions:
                questions = [
                    line.strip().lstrip("-*").strip()
                    for line in text.splitlines()
                    if line.strip()
                ]

        return [question for question in questions if question][:3]

    @classmethod
    def generate_suggested_questions(cls, histories: str) -> list[str]:
        """根据传递的历史信息生成最多不超过3个的建议问题"""
        # 1.创建prompt
        prompt = ChatPromptTemplate.from_messages([
            ("system", SystemPromptLibraryService().get_prompt_or_default("conversation_suggested_questions_template")),
            ("human", "{histories}")
        ])

        # 2.通过动态模型注册表加载模型，避免硬编码静态配置导致 401
        llm = cls._load_summary_llm()
        from internal.lib.structured_output import with_structured_output_fallback
        structured_llm = with_structured_output_fallback(llm, SuggestedQuestions)

        # 3.构建链应用
        chain = prompt | structured_llm

        # 4.调用链并获取建议问题列表
        try:
            suggested_questions = chain.invoke({"histories": histories})
        except Exception as exc:
            logging.warning("建议问题结构化输出失败，降级为文本解析: %s", exc)
            try:
                plain_response = (prompt | llm).invoke({"histories": histories})
                return cls._parse_suggested_questions(plain_response)
            except Exception as fallback_exc:
                logging.exception("建议问题文本兜底失败: %s", fallback_exc)
                return []

        # 5.提取建议问题列表
        questions = []
        try:
            if suggested_questions and hasattr(suggested_questions, "questions"):
                questions = suggested_questions.questions
        except Exception as e:
            logging.exception(f"生成建议问题出错, suggested_questions: {suggested_questions}, 错误信息: {str(e)}")
        if len(questions) > 3:
            questions = questions[:3]

        return questions

    def save_agent_thoughts(
        self,
        account_id: UUID,
        app_id: UUID,
        app_config: dict[str, Any],
        conversation_id: UUID,
        message_id: UUID,
        agent_thoughts: list[AgentThought],
        routing_decision: dict[str, Any] | None = None,
    ):
        """存储智能体推理步骤消息"""
        # 1.定义变量存储推理位置及总耗时
        # 计费/耗时口径用**原始事件列表**计算（与历史一致，不因落库合并而变化）
        position = 0
        usage_summary = summarize_agent_thoughts(agent_thoughts)
        # 落库用合并后的列表：同一 id 的流式 AGENT_MESSAGE 分块合并为一条
        # （流式回答每个 token chunk 一条，长回答数百条；逐条落库 = 数百次带完整
        #  messages JSONB 的单条 commit，实测 438 条 ≈ 39s 流末尾延迟）
        persisted_thoughts = _merge_streaming_message_thoughts(agent_thoughts)

        # 2.在子线程中重新查询conversation以及message，确保对象会被子线程的会话管理到
        conversation = self.get(Conversation, conversation_id)
        message = self.get(Message, message_id)

        # 2.1 防御：会话/消息已被删除或查询失败（并发清理/回收站/跨线程会话隔离）时不抛异常。
        # 历史缺陷：message 为 None 时下方 message.id 直接 AttributeError，导致整条持久化链路
        # （含已创建的部分 thoughts、answer 回写、计费）全部失败，且异常吞掉后调用方无法感知。
        # 此处安全早退——消息都不存在了，推理步骤也没有挂载对象，跳过落库并保留调用方流程。
        if conversation is None:
            logging.warning(
                "save_agent_thoughts 跳过：会话不存在或已被删除 conversation_id=%s", conversation_id,
            )
            return
        if message is None:
            logging.warning(
                "save_agent_thoughts 跳过：消息不存在或已被删除 message_id=%s conversation_id=%s",
                message_id, conversation_id,
            )
            return

        # 3.循环遍历所有的智能体推理过程执行存储操作
        # last_message_thought：最后一条 AGENT_MESSAGE（循环外统一更新消息统计，见第 8 步）
        last_message_thought: AgentThought | None = None
        for agent_thought in persisted_thoughts:
            # 4.0 增量进度帧（长命令 stdout/stderr 中间态）只服务实时 SSE：
            #     payload.partial=True 的事件不落库，避免一次 npm install 产生成百上千行
            #     进度记录；终态事件仍会完整落库（含最终输出预览）。
            if _is_partial_progress_thought(agent_thought):
                continue
            # 4.存储长期记忆召回、推理、消息、动作、知识库检索等步骤
            # 注意：AGENT_PROGRESS 为用户面任务进度（步骤清单/智能体卡片明细），
            # 必须落库，否则刷新页面后用户面的进度叙述会整段丢失。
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
                # 5.更新位置及总耗时
                position += 1

                # 6.创建智能体消息推理步骤
                self.create(
                    MessageAgentThought,
                    app_id=app_id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    invoke_from=message.invoke_from,
                    created_by=account_id,
                    position=position,
                    event=agent_thought.event,
                    thought=agent_thought.thought,
                    observation=agent_thought.observation,
                    tool=agent_thought.tool,
                    tool_input=agent_thought.tool_input,
                    # 消息相关数据
                    message=agent_thought.message,
                    message_token_count=agent_thought.message_token_count,
                    message_unit_price=agent_thought.message_unit_price,
                    message_price_unit=agent_thought.message_price_unit,
                    # 答案相关字段
                    answer=agent_thought.answer,
                    answer_token_count=agent_thought.answer_token_count,
                    answer_unit_price=agent_thought.answer_unit_price,
                    answer_price_unit=agent_thought.answer_price_unit,
                    # Agent推理统计相关
                    total_token_count=agent_thought.total_token_count,
                    total_price=agent_thought.total_price,
                    latency=agent_thought.latency,
                )

            # 7.检测事件是否为Agent_message
            if agent_thought.event == QueueEvent.AGENT_MESSAGE.value:
                # 7.1 message.answer 权威来源在外层（_stream_single_agent / direct_answer 的
                # collected_answer 已按分块累加出完整长文并写入）。这里的 AGENT_MESSAGE
                # 是单条分块或空 answer 的 token 统计事件，逐条覆盖会互相抹除导致
                # 落库残缺/为空（历史缺陷：deep agent 输出 2000+ 字，落库只剩 4 字）。
                # 因此仅当 message.answer 尚未被外层写入（为空）时才用本事件内容兜底回填。
                #
                # 逐条 UPDATE 无意义且昂贵：流式回答每个 token chunk 都是一条 AGENT_MESSAGE
                # （长回答数百条），逐条 update 会产生数百次 UPDATE（叠加 expire_on_commit
                # 后的重新 SELECT，实测约 580 次 DB 往返、近 40s 流末尾延迟）。
                # 这里只记录最后一条，循环外统一更新一次（后写覆盖前写，与逐条更新等价）。
                last_message_thought = agent_thought

            # 11.判断是否为停止或者错误，如果是则需要更新消息状态
            if agent_thought.event in [QueueEvent.TIMEOUT.value, QueueEvent.STOP.value, QueueEvent.ERROR.value]:
                self.update(
                    message,
                    status=agent_thought.event,
                    error=agent_thought.observation,
                )
                break

        # 8.统一更新消息统计信息（AGENT_MESSAGE 的最后一条 + 整轮 usage 汇总），每轮一次
        if last_message_thought is not None:
            has_answer_payload = bool(
                last_message_thought.answer is not None
                and str(last_message_thought.answer) != ""
            )
            current_answer = str(getattr(message, "answer", "") or "")
            update_kwargs: dict[str, Any] = {
                "message_token_count": last_message_thought.message_token_count,
                "message_unit_price": last_message_thought.message_unit_price,
                "message_price_unit": last_message_thought.message_price_unit,
                "answer_token_count": last_message_thought.answer_token_count,
                "answer_unit_price": last_message_thought.answer_unit_price,
                "answer_price_unit": last_message_thought.answer_price_unit,
                "total_token_count": usage_summary.total_token_count,
                "total_price": usage_summary.total_price,
                "latency": usage_summary.latency,
            }
            # 消息上下文（messages JSON）有值时随事件更新（与历史行为一致）
            if getattr(last_message_thought, "message", None):
                update_kwargs["message"] = last_message_thought.message
            if has_answer_payload and not current_answer:
                # 仅当 message.answer 尚未被外层写入（为空）时用事件内容兜底回填，
                # 避免分块/统计事件覆盖外层已聚合写入的完整长文
                update_kwargs["answer"] = last_message_thought.answer
            logging.info(
                "Updating message %s with answer length: %s",
                message_id,
                len(str(update_kwargs.get("answer") or "")),
            )
            self.update(message, **update_kwargs)

        # 12.长期记忆汇总与会话命名：每轮各执行一次（**必须在 thought 循环之外**）
        # 历史缺陷：这两步原先放在循环内的 AGENT_MESSAGE 分支里，而流式回答的每个 token
        # chunk 都是一条 AGENT_MESSAGE（长回答可达数百条）——等于每轮对话触发数百次摘要
        # LLM 调用（实测 163 条 chunk ≈ 5 分钟），流末尾长时间不结束，前端一直停在
        # 「回答中」（用户观感：回答已完整但光标一直闪、无法发起新提问）。
        # 命名同理：一旦命名调用失败，conversation.name 不变，会逐条 chunk 重试。
        # 语义不变：摘要/名称只依赖 query + 最终 answer + 既有 summary，与具体 thought 无关；
        # 且仅在**本轮确有回答**（存在 AGENT_MESSAGE）时才做——无回答的轮次（纯错误/中断）
        # 本就没有可摘要内容，避免白调 LLM。
        if last_message_thought is not None:
            # 分段摘要不再依赖「长期记忆开关」：它是上下文治理的核心能力，
            # 关闭长期记忆不应导致 20 轮后失忆。异步执行，避免拖慢流收尾。
            self._schedule_segment_close(
                conversation_id=conversation_id, account_id=account_id
            )
            if conversation.is_new or conversation.name == "New Conversation":
                self._generate_conversation_name_and_update(
                    conversation_id=conversation.id,
                    query=message.query,
                    account_id=account_id,
                    answer_preview=message.answer or "",
                )

        # 平台触发（管理端调试/治理复用对话运行时）绝不扣用户；quota 只归平台成本。
        _platform_trigger = False
        try:
            from internal.service.model_failover_context import (
                TRIGGER_PLATFORM,
                get_model_failover_context,
                normalize_trigger_kind,
            )

            _ctx = get_model_failover_context()
            _platform_trigger = bool(
                _ctx is not None
                and normalize_trigger_kind(getattr(_ctx, "trigger_kind", None))
                == TRIGGER_PLATFORM
            )
        except Exception:
            _platform_trigger = False
        if (
            usage_summary.total_token_count > 0
            and self.credit_service is not None
            and not _platform_trigger
        ):
            self.credit_service.consume_for_message(
                account_id,
                message.id,
                token_count=usage_summary.total_token_count,
            )

    def _schedule_segment_close(
        self, conversation_id: UUID, account_id: UUID | None = None
    ) -> None:
        """轮后异步判断是否关段（分段摘要 + 事实台账）。

        放在后台线程：摘要是一次 LLM 调用（可能 8–10s），不能拖慢 SSE 收尾；
        线程内通过 injector 新建服务，避免跨线程复用 scoped session。
        """
        try:
            import threading

            from internal.lib.runtime_context import run_in_app_context

            def _run() -> None:
                try:
                    from app.http.module import injector
                    from internal.service.context_segment_service import (
                        ContextSegmentService,
                    )

                    injector.get(ContextSegmentService).maybe_close_after_turn(
                        conversation_id, account_id=account_id
                    )
                except Exception:
                    logger.warning("分段摘要异步执行失败（保留原文）", exc_info=True)

            from internal.service.model_failover_context import propagate_context

            threading.Thread(
                target=propagate_context(run_in_app_context(_run)), daemon=True
            ).start()
        except Exception:
            logger.debug("启动分段摘要线程失败（保留原文）", exc_info=True)

    def _count_conversation_messages(self, conversation_id: UUID) -> int:
        """消息数：优先读计数器（长会话 O(1)），未回填时 COUNT 一次并缓存。"""
        conversation = (
            self.db.session.query(Conversation)
            .filter(Conversation.id == conversation_id)
            .first()
        )
        if conversation is not None and int(conversation.message_seq or 0) > 0:
            return int(conversation.message_seq)
        count = self.db.session.query(func.count(Message.id)).filter(
            Message.conversation_id == conversation_id,
            Message.is_deleted == False,
        ).scalar() or 0
        if conversation is not None and count:
            try:
                self.update(conversation, message_seq=count)
            except Exception:
                logger.debug("回填 message_seq 失败（不影响计数）", exc_info=True)
        return int(count)

    def bump_message_seq(self, conversation_id: UUID, delta: int = 1) -> None:
        """消息创建/删除时维护计数器；失败只记日志（读取侧会回退 COUNT）。"""
        try:
            with self.db.auto_commit():
                self.db.session.query(Conversation).filter(
                    Conversation.id == conversation_id
                ).update(
                    {
                        Conversation.message_seq: func.coalesce(
                            Conversation.message_seq, 0
                        )
                        + delta
                    },
                    synchronize_session=False,
                )
        except Exception:
            logger.debug("更新 message_seq 失败（读取侧回退 COUNT）", exc_info=True)

    def ensure_structured_conversation_title(
        self, conversation: Conversation | None, query: str
    ) -> str:
        """首条消息落库前写入结构化标题（哨兵才写，幂等，不调模型）。

        与 ``_generate_conversation_name_and_update``（流收尾的 LLM 语义标题）
        构成两级：结构化标题保证「任何入口、任何失败路径都有可读标题」，
        LLM 成功后再覆盖为更易指代的语义标题。
        """
        if conversation is None:
            return ""
        current = str(getattr(conversation, "name", "") or "").strip()
        if current not in CONVERSATION_NAME_SENTINELS:
            return current
        title = build_structured_conversation_title(query)
        if not title or title == current:
            return current
        self.update(conversation, name=title)
        return title

    def _generate_conversation_name_and_update(
            self,
            conversation_id: UUID,
            query: str,
            account_id: UUID | None = None,
            *,
            answer_preview: str = "",
    ) -> None:
        """生成会话名字并更新（首轮回答要点参与命名，见 generate_conversation_name）"""
        # 1.根据会话id获取会话；先把首条消息结构化标题落库（LLM 失败/超时也有可读标题）
        conversation = self.get(Conversation, conversation_id)
        if conversation is not None:
            self.ensure_structured_conversation_title(conversation, query)
        normalized_query = self._normalize_conversation_name_query(query)

        # 2.命中同query缓存时直接复用主题，避免重复调用模型
        cached_conversation_name = self._get_cached_conversation_name(
            conversation_id=conversation_id,
            normalized_query=normalized_query,
        )
        if cached_conversation_name:
            if conversation.name != cached_conversation_name:
                self.update(
                    conversation,
                    name=cached_conversation_name,
                )
            return

        # 3.同query无缓存时，调用模型重新生成主题并写入临时缓存
        new_conversation_name = self.generate_conversation_name(
            normalized_query,
            account_id=account_id,
            answer_preview=answer_preview,
        )
        self._set_cached_conversation_name(
            conversation_id=conversation_id,
            normalized_query=normalized_query,
            conversation_name=new_conversation_name,
        )

        # 4.调用更新服务更新会话名称
        if conversation.name != new_conversation_name:
            self.update(
                conversation,
                name=new_conversation_name,
            )



    def summarize_conversation_credits(
        self,
        conversation_id: UUID,
        account: Account,
    ) -> dict:
        """会话算力消耗汇总：每条消息的消耗 + 会话累计（供聊天卡片回显历史）。

        数据源是 `credit_transaction`（`transaction_type='consume'`、
        `source_id=message_id`）——即用户**实际被扣**的算力值，与实时流的
        `billing_final`（2026-10-08 起同样携带实扣额）口径一致。
        按 message_id 汇总后取净额绝对值（退款/回补会抵消）。
        """
        self.get_conversation(conversation_id, account)

        # JOIN 直接用会话条件筛交易：避免把全量 message id 装进 IN 列表
        # （数万轮长会话会触发驱动参数上限/超大查询，是单会话先崩的接口）。
        # 不额外过滤 Message.is_deleted：与旧口径一致（软删消息的消耗仍计入）。
        rows = (
            self.db.session.query(
                CreditTransaction.source_id,
                func.sum(CreditTransaction.amount),
            )
            .join(Message, Message.id == CreditTransaction.source_id)
            .filter(
                Message.conversation_id == conversation_id,
                CreditTransaction.transaction_type == "consume",
            )
            .group_by(CreditTransaction.source_id)
            .all()
        )
        message_credits: dict[str, int] = {}
        for source_id, amount in rows:
            if source_id is None:
                continue
            message_credits[str(source_id)] = abs(int(amount or 0))
        return {
            "total_credits": sum(message_credits.values()),
            "message_credits": message_credits,
        }

    def get_conversation(self, conversation_id: UUID, account: Account) -> Conversation:
        """根据传递的会话id+account获取指定的会话消息"""
        # 1.根据conversation_id查询指定的会话消息
        conversation = self.get(Conversation, conversation_id)
        if (
            not conversation
            or conversation.created_by != account.id
            or conversation.is_deleted
        ):
            raise NotFoundException("该会话不存在或被删除 请核实后重试")

        # 2.校验通过返回会话d
        return conversation

    def get_execution_target(
        self, conversation_id: UUID, account: Account
    ) -> ExecutionTarget:
        """读取会话执行位置：desktop_device_id 为空=云端，否则=指定设备。"""
        return ExecutionTarget.from_conversation(
            self.get_conversation(conversation_id, account)
        )

    def update_execution_target(
        self,
        conversation_id: UUID,
        account: Account,
        *,
        scope: str,
        device_id: str = "",
    ) -> ExecutionTarget:
        """切换会话执行位置（云 -> 设备 / 设备 -> 云 / 换设备）。

        这里只写绑定，不检查设备在线：离线可先绑定，执行时由 resolver 给出
        「指定设备不可用」明确错误（与聊天请求 `device_id` 语义一致）。
        """
        conversation = self.get_conversation(conversation_id, account)
        normalized_scope = str(scope or "").strip().lower()
        normalized_device = str(device_id or "").strip()
        if normalized_scope == "cloud":
            if conversation.desktop_device_id:
                self.update(conversation, desktop_device_id=None)
            return ExecutionTarget.cloud()
        if normalized_scope != "device":
            raise NotFoundException("执行位置不合法：仅支持 cloud / device")
        if not normalized_device:
            raise NotFoundException("选择设备执行时 device_id 不能为空")
        from internal.service.desktop_device_service import DesktopDeviceService

        if not DesktopDeviceService(db=self.db).device_bindable(
            account.id, normalized_device
        ):
            raise NotFoundException(
                "指定的设备不存在或已解绑，请在设备列表中选择其他设备后重试"
            )
        self.update(conversation, desktop_device_id=normalized_device)
        return ExecutionTarget.device(normalized_device)

    @staticmethod
    def _running_conversation_ids(conversation_ids) -> set:
        """批量判断哪些会话正在执行（移动端会话列表的「运行中」徽标）。

        信号由 `assistant_agent_service.chat()` 在流执行期间写入 Redis，
        正常结束（含客户端断开）在 finally 立即清除；TTL 兜底防进程异常残留。
        """
        ids = [str(cid) for cid in conversation_ids if cid]
        if not ids:
            return set()
        try:
            from redis import Redis

            from app.http.module import injector

            redis = injector.get(Redis)
            pipe = redis.pipeline()
            for cid in ids:
                pipe.exists(f"{CONVERSATION_RUNNING_KEY_PREFIX}{cid}")
            return {cid for cid, hit in zip(ids, pipe.execute()) if hit}
        except Exception:
            logger.warning("查询会话执行态失败（降级为无运行中标记）", exc_info=True)
            return set()

    @staticmethod
    def _device_scope_filters(device_scope: str | None) -> list:
        """位置过滤条件（供 recent 系列复用）。

        - 空 / None：不过滤（保持既有混排语义）；
        - `"cloud"`：仅云端会话（`desktop_device_id IS NULL`）；
        - 具体设备 id：仅该设备上的会话。
        """
        scope = str(device_scope or "").strip()
        if not scope:
            return []
        if scope.lower() == "cloud":
            return [Conversation.desktop_device_id.is_(None)]
        return [Conversation.desktop_device_id == scope]

    def get_recent_conversations(
        self, account: Account, limit: int = 20, device_scope: str | None = None
    ) -> list[dict]:
        """获取当前账号最近会话列表（包含辅助Agent、应用调试与公开应用预览会话）。

        归属口径：**所有条目都必须 `created_by == account.id`**。公开应用预览会话
        （service_api）由 `PublicAgentA2AService` 以 `app.account_id` 创建，因此只有
        应用所有者能看到自己的预览会话；OpenAPI / 微信等终端用户会话的 created_by
        是 end_user id，不会进入任何账号的最近列表。

        `device_scope`：移动端「按执行位置分区」的过滤——
        `"cloud"` 仅云端会话（`desktop_device_id IS NULL`）；具体设备 id 仅该设备
        会话；空/None 保持既有混排语义（向后兼容）。
        """
        safe_limit = max(1, min(limit, 1000))
        message_scan_limit = max(80, safe_limit * 30)

        # 1.查询当前账号的最近消息，并按会话去重。
        #    归属口径：`Message.created_by == account.id` 是**唯一权威过滤**。
        #    公开应用预览会话（service_api）的 created_by 是**应用所有者**
        #    （`PublicAgentA2AService` 创建时写入 `app.account_id`），因此只有
        #    所有者能在自己的最近列表看到；其他账号绝不可见。历史实现把
        #    service_api 消息单独**全量**查询后混排，导致任何新账号都能看到
        #    超级管理员的公开应用预览会话（跨账号会话与全文泄漏）。
        recent_messages = (
            self.db.session.query(Message)
            # 位置过滤必须**在消息截断之前**生效：先取最近 N 条消息、再按设备过滤会话，
            # 会让「设备会话较旧 + 云端消息很多」的账号永远查不到设备会话
            # （入口显示 N 个会话、点进去空列表，2026-11-17 修复）。
            .join(Conversation, Conversation.id == Message.conversation_id)
            .filter(
                Message.created_by == account.id,
                Message.invoke_from.in_(
                    [
                        InvokeFrom.ASSISTANT_AGENT.value,
                        InvokeFrom.DEBUGGER.value,
                        InvokeFrom.SERVICE_API.value,
                        # 定时任务会话**不再逐条进最近列表**：它们按任务聚合展示
                        # （`list_schedule_groups`），逐条列出会把列表灌满且无法归属。
                    ]
                ),
                Message.status.in_([MessageStatus.STOP.value, MessageStatus.NORMAL.value]),
                # 注意：**不能**要求 answer != ""。用户刚发出、仍在生成的会话此时
                # answer 为空，一旦过滤掉，用户就「看不见正在工作的会话」，也没法
                # 点进去看进度（2026-11-22 实测反馈）。失败的会话同理需要可见，
                # 才能看到失败原因并重发。
                ~Message.is_deleted,
                Conversation.created_by == account.id,
                ~Conversation.is_deleted,
                Conversation.parent_conversation_id.is_(None),
                *self._device_scope_filters(device_scope),
            )
            .order_by(desc(Message.created_at))
            .limit(message_scan_limit)
            .all()
        )

        message_by_conversation = OrderedDict()
        for message in recent_messages:
            if message.conversation_id in message_by_conversation:
                continue
            message_by_conversation[message.conversation_id] = message
            if len(message_by_conversation) >= safe_limit:
                break

        if not message_by_conversation:
            return []

        conversation_ids = list(message_by_conversation.keys())

        # 2.批量查询会话数据：账号归属是唯一放行条件（defense in depth，
        #    即使消息侧过滤未来被改动，也不会把他人会话带进列表）。
        conversations = (
            self.db.session.query(Conversation)
            .filter(
                Conversation.id.in_(conversation_ids),
                Conversation.created_by == account.id,
                ~Conversation.is_deleted,
                # 嵌套任务会话不进最近会话列表（在主会话任务树里查看）。
                Conversation.parent_conversation_id.is_(None),
                *self._device_scope_filters(device_scope),
            )
            .all()
        )
        conversation_map = {conversation.id: conversation for conversation in conversations}

        # 3.为调试会话、公开应用会话批量查询应用信息，以及为assistant_agent查询应用名称
        app_ids = {
            message.app_id
            for message in message_by_conversation.values()
            if message.invoke_from in (
                InvokeFrom.DEBUGGER.value,
                InvokeFrom.SERVICE_API.value,
            )
        }

        # 注：这里曾把 env `ASSISTANT_AGENT_ID` 加进 app_ids 富化 app_map，但组装
        # （`_build_recent_conversation_results`）的 assistant_agent 分支用的是常量
        # `ASSISTANT_AGENT_DISPLAY_NAME`、根本不查 app_map —— 属**死富化**，且该 env
        # 值在生产是悬空 id。已随幽灵 app 根治一并删除。

        apps = (
            self.db.session.query(App)
            .filter(App.id.in_(app_ids))
            .all()
            if app_ids
            else []
        )
        app_map = {app.id: app for app in apps}

        # 4.组装响应列表（共享纯逻辑，供同步/异步版本复用）
        return self._build_recent_conversation_results(
            message_by_conversation,
            conversation_map,
            app_map,
            account,
            running_ids=self._running_conversation_ids(conversation_map.keys()),
        )

    def _build_recent_conversation_results(
        self,
        message_by_conversation: OrderedDict,
        conversation_map: dict,
        app_map: dict,
        account: Account,
        running_ids: set | None = None,
    ) -> list[dict]:
        """组装最近会话响应列表（纯逻辑，不依赖 app context）。"""
        results = []
        for message in message_by_conversation.values():
            conversation = conversation_map.get(message.conversation_id)
            if not conversation:
                continue

            # 定时任务会话不进入本列表（查询侧已排除），故不再有 "schedule" 分支
            source_type = (
                "assistant_agent"
                if message.invoke_from == InvokeFrom.ASSISTANT_AGENT.value
                else "public_app"
                if message.invoke_from == InvokeFrom.SERVICE_API.value
                else "app_debugger"
            )
            app_id = ""
            app_name = ""
            agent_name = ""
            is_active = False

            if source_type == "assistant_agent":
                agent_name = ASSISTANT_AGENT_DISPLAY_NAME
                is_active = account.assistant_agent_conversation_id == conversation.id
            else:
                app = app_map.get(message.app_id)
                if not app:
                    continue
                app_id = str(app.id)
                app_name = app.name
                if source_type == "app_debugger":
                    is_active = app.debug_conversation_id == conversation.id

            results.append(
                {
                    "id": str(conversation.id),
                    "name": conversation.name,
                    "source_type": source_type,
                    "invoke_from": conversation.invoke_from or message.invoke_from,
                    "app_id": app_id,
                    "app_name": app_name,
                    "agent_name": agent_name,
                    "message_id": str(message.id),
                    "is_active": is_active,
                    # 置顶回显（会话列表需要渲染置顶标记；DB 列为 NOT NULL）
                    "is_pinned": bool(getattr(conversation, "is_pinned", False)),
                    # 是否正在执行（移动端会话列表的「运行中」徽标）
                    "is_running": str(conversation.id) in (running_ids or set()),
                    # 执行位置标识（移动端对话页给每条会话标「云端/设备」）
                    "desktop_device_id": conversation.desktop_device_id,
                    "latest_message_at": datetime_to_timestamp(message.created_at),
                    "created_at": datetime_to_timestamp(conversation.created_at),
                    "human_message": message.query,
                    "ai_message": message.answer,
                }
            )

        # 响应契约：最近活跃的会话在最前（前端日期分组依赖此顺序的稳定语义）。
        results.sort(key=lambda item: item["latest_message_at"], reverse=True)
        return results

    async def get_recent_conversations_async(
        self,
        account: Account,
        limit: int = 20,
        device_scope: str | None = None,
    ) -> list[dict]:
        """异步版本：async session 直查最近会话列表，不占用工作线程。

        async 数据库未启用时降级到同步实现（asyncio.to_thread 线程池执行），
        保证在任何部署形态下都可用。`device_scope` 语义同同步版。
        """
        session = async_db.session_factory()
        if session is None:
            return await to_thread_in_app_context(
                self.get_recent_conversations, account, limit, device_scope
            )

        safe_limit = max(1, min(limit, 1000))
        message_scan_limit = max(80, safe_limit * 30)

        async with session as session:
            # 与同步版同一权威口径：`Message.created_by == account.id` 过滤。
            # service_api（公开应用预览）会话的所有者是应用所有者，只有所有者可见。
            recent_messages = list(
                (
                    await session.scalars(
                        select(Message)
                        # 同同步版：位置过滤在消息截断前生效（否则设备旧会话会被挤出扫描窗口）
                        .join(Conversation, Conversation.id == Message.conversation_id)
                        .where(
                            Message.created_by == account.id,
                            Message.invoke_from.in_(
                                [
                                    InvokeFrom.ASSISTANT_AGENT.value,
                                    InvokeFrom.DEBUGGER.value,
                                    InvokeFrom.SERVICE_API.value,
                                    # 同同步版：定时任务会话不进最近列表（改按任务聚合）
                                ]
                            ),
                            Message.status.in_(
                                [MessageStatus.STOP.value, MessageStatus.NORMAL.value]
                            ),
                            # 不要求 answer 非空：进行中的会话必须立刻可见
                            ~Message.is_deleted,
                            Conversation.created_by == account.id,
                            ~Conversation.is_deleted,
                            Conversation.parent_conversation_id.is_(None),
                            *self._device_scope_filters(device_scope),
                        )
                        .order_by(desc(Message.created_at))
                        .limit(message_scan_limit)
                    )
                ).all()
            )

            message_by_conversation = OrderedDict()
            for message in recent_messages:
                if message.conversation_id in message_by_conversation:
                    continue
                message_by_conversation[message.conversation_id] = message
                if len(message_by_conversation) >= safe_limit:
                    break

            if not message_by_conversation:
                return []

            conversation_ids = list(message_by_conversation.keys())

            conversations = list(
                (
                    await session.scalars(
                        select(Conversation)
                        .where(
                            Conversation.id.in_(conversation_ids),
                            Conversation.created_by == account.id,
                            ~Conversation.is_deleted,
                            # 嵌套任务会话不进最近会话列表（与同步版一致）。
                            Conversation.parent_conversation_id.is_(None),
                            *self._device_scope_filters(device_scope),
                        )
                    )
                ).all()
            )
            conversation_map = {conversation.id: conversation for conversation in conversations}

            app_ids = {
                message.app_id
                for message in message_by_conversation.values()
                if message.invoke_from
                in (
                    InvokeFrom.DEBUGGER.value,
                    InvokeFrom.SERVICE_API.value,
                )
            }

            app_map = {}
            if app_ids:
                apps = list(
                    (
                        await session.scalars(select(App).where(App.id.in_(app_ids)))
                    ).all()
                )
                app_map = {app.id: app for app in apps}

        return self._build_recent_conversation_results(
            message_by_conversation,
            conversation_map,
            app_map,
            account,
            running_ids=self._running_conversation_ids(conversation_map.keys()),
        )

    def get_conversation_placements(self, account: Account) -> list[dict]:
        """按执行位置聚合「有会话的」位置（移动端会话入口用）。

        规则（与产品确认一致）：
        - **只有产生过会话的位置才出现**——自动发现/刚绑定但没用过的设备不出现；
        - 清空某位置全部会话后该位置自然消失（每次实时聚合，无缓存）；
        - **云端置顶**，设备按最近活跃降序。

        口径与 `get_recent_conversations` 严格一致（统计有有效消息且答案非空的
        会话，含**本账号作为所有者**的公开应用预览会话），保证入口上的计数
        与点进去看到的列表一致。
        """
        valid_message = (
            self.db.session.query(Message.conversation_id)
            .filter(
                Message.conversation_id == Conversation.id,
                Message.status.in_(
                    [MessageStatus.STOP.value, MessageStatus.NORMAL.value]
                ),
                # 与最近会话列表同口径：运行中的会话也计入（不再要求 answer 非空）
                ~Message.is_deleted,
            )
            .exists()
        )
        rows = (
            self.db.session.query(
                Conversation.desktop_device_id,
                func.count(Conversation.id).label("conv_count"),
                func.max(Conversation.updated_at).label("last_active_at"),
            )
            .filter(
                Conversation.created_by == account.id,
                Conversation.invoke_from.in_(
                    [
                        InvokeFrom.ASSISTANT_AGENT.value,
                        InvokeFrom.DEBUGGER.value,
                        InvokeFrom.SERVICE_API.value,
                    ]
                ),
                ~Conversation.is_deleted,
                valid_message,
            )
            .group_by(Conversation.desktop_device_id)
            .all()
        )
        if not rows:
            return []

        device_ids = [row.desktop_device_id for row in rows if row.desktop_device_id]
        name_map: dict = {}
        online_map: dict[str, bool] = {}
        machine_map: dict[str, str] = {}
        if device_ids:
            from internal.service.desktop_device_service import DesktopDeviceService

            device_rows = (
                self.db.session.query(DesktopDevice)
                .filter(
                    DesktopDevice.account_id == account.id,
                    DesktopDevice.device_id.in_(device_ids),
                )
                .all()
            )
            # 同机归并：换安装形态/重装后旧 device_id 会被解绑，但同一台机器
            # 以新身份在线。会话仍归属旧 device_id，在线态必须按机器身份归并，
            # 否则「设备列表显示在线、会话分组说离线」（2026-12-03 实测）。
            machine_keys = {
                str(getattr(device, "machine_key", "") or "")
                for device in device_rows
                if str(getattr(device, "machine_key", "") or "")
            }
            online_machine_keys: set[str] = set()
            if machine_keys:
                online_machine_keys = {
                    str(getattr(sibling, "machine_key", "") or "")
                    for sibling in self.db.session.query(DesktopDevice)
                    .filter(
                        DesktopDevice.account_id == account.id,
                        DesktopDevice.machine_key.in_(machine_keys),
                    )
                    .all()
                    if DesktopDeviceService._effective_status(sibling) == "online"
                }
            for device in device_rows:
                name_map[device.device_id] = device.name
                machine_key = str(getattr(device, "machine_key", "") or "")
                machine_map[device.device_id] = machine_key
                online_map[device.device_id] = (
                    DesktopDeviceService._effective_status(device) == "online"
                    or bool(machine_key) and machine_key in online_machine_keys
                )

        items: list[dict] = []
        for row in rows:
            if row.desktop_device_id:
                items.append(
                    {
                        "type": "device",
                        "device_id": row.desktop_device_id,
                        # 设备已被移除时原名不可得，前端以「未知设备」兜底
                        "name": name_map.get(row.desktop_device_id) or "",
                        # 在线态以本接口为**唯一权威**：前端不得再用设备列表自行判定
                        "online": bool(online_map.get(row.desktop_device_id)),
                        "machine_key": machine_map.get(row.desktop_device_id, ""),
                        "count": int(row.conv_count or 0),
                        "last_active_at": datetime_to_timestamp(row.last_active_at),
                    }
                )
            else:
                items.append(
                    {
                        "type": "cloud",
                        "device_id": None,
                        "name": None,
                        "online": True,
                        "machine_key": "",
                        "count": int(row.conv_count or 0),
                        "last_active_at": datetime_to_timestamp(row.last_active_at),
                    }
                )

        # 云端置顶（只要有会话）；其余按最近活跃降序
        items.sort(
            key=lambda item: (
                0 if item["type"] == "cloud" else 1,
                -(item["last_active_at"] or 0),
            )
        )
        return items

    # ------------------------------------------------------------------
    # 定时任务会话：按任务聚合 + 按天展开
    # ------------------------------------------------------------------

    def list_schedule_groups(
        self,
        account: Account,
        *,
        limit: int = 50,
        max_conversations: int = 2000,
    ) -> list[dict]:
        """把该账号的定时任务会话**按任务聚合**成任务卡（含按天分组的日期列表）。

        为什么按任务聚合而不是逐条列出：每次执行都会新建一条独立会话，逐条展示
        会把会话列表灌满（实测单账号可达数十条），而它们都是"自动执行"的记录，
        逐条列出既不可读也无法归属。聚合后一条任务一行，展开按天看执行历史。

        过滤口径（三个条件缺一不可）：
        - ``schedule_task_id IS NOT NULL``：本次改造前的历史会话没有任务归属
          （孤儿），不进聚合列表（数据保留、不删除）；
        - ``schedule_trigger_type <> 'once'``：**单次任务不进列表**（用户要求），
          用快照判断而非 JOIN —— once 任务执行后任务与运行记录会被物理删除；
        - ``is_deleted = false``。

        日期按**业务时区**分组（与调度时区同源），因为任务本身按业务时区触发，
        用 UTC 切分会把晚间执行划到前一天。

        ``run_count`` / ``last_run_at`` **以 schedule_task_run 为准**，不以会话数：
        reuse_task（复用同一会话）与 bound（写入指定会话）模式下多次执行共用一个
        会话，按会话数会少算；bound 会话若还带着绑定前的历史消息，按会话数更会错算。
        日期列表仍按**会话**归组——它是「点进去看那天的执行现场」的入口，共享会话
        天然只有一条（全部执行都在其中），不需要也不应该拆成多天。

        Returns:
            任务卡列表，按最近执行时间倒序。每项含任务信息、执行次数与 ``dates``
            （``{date, count, latest_conversation_id}``，按日期倒序）。
        """
        from internal.entity.schedule_task_entity import ScheduleTaskStatus
        from internal.service.schedule_task_service import TRIGGER_TYPE_ONCE

        rows = (
            self.db.session.query(Conversation)
            .filter(
                Conversation.created_by == account.id,
                Conversation.invoke_from == InvokeFrom.SCHEDULE.value,
                Conversation.schedule_task_id.isnot(None),
                func.coalesce(Conversation.schedule_trigger_type, "")
                != TRIGGER_TYPE_ONCE,
                Conversation.is_deleted == False,
            )
            .order_by(desc(Conversation.created_at))
            .limit(max(1, min(max_conversations, 10000)))
            .all()
        )
        if not rows:
            return []

        grouped: OrderedDict[str, list[Conversation]] = OrderedDict()
        for conversation in rows:
            grouped.setdefault(str(conversation.schedule_task_id), []).append(conversation)

        task_ids = list(grouped.keys())[: max(1, min(limit, 200))]
        task_records = (
            self.db.session.query(ScheduleTask)
            .filter(ScheduleTask.id.in_([UUID(tid) for tid in task_ids]))
            .all()
        )
        task_map = {str(task.id): task for task in task_records}
        # 执行次数**以 schedule_task_run 为准**：reuse_task/bound 模式下多次执行复用
        # 同一个会话、bound 会话还可能带着任务创建前的历史消息，按会话数统计会
        # 少算/错算（2026-11-24 上下文三模式）。单条聚合 SQL 取计数与最近执行时间。
        run_stats: dict[str, tuple[int, object]] = {}
        try:
            stats_rows = (
                self.db.session.query(
                    ScheduleTaskRun.schedule_task_id,
                    func.count(ScheduleTaskRun.id),
                    func.max(ScheduleTaskRun.started_at),
                )
                .filter(
                    ScheduleTaskRun.schedule_task_id.in_(
                        [UUID(tid) for tid in task_ids]
                    )
                )
                .group_by(ScheduleTaskRun.schedule_task_id)
                .all()
            )
            run_stats = {
                str(row[0]): (int(row[1] or 0), row[2]) for row in stats_rows
            }
        except Exception:
            logger.warning(
                "统计定时任务执行次数失败，回退按会话数统计", exc_info=True
            )

        tz = _schedule_business_timezone()
        results: list[dict] = []
        for task_id in task_ids:
            conversations = grouped[task_id]
            task = task_map.get(task_id)
            # 任务已被删除：名称回退到会话名（会话名由任务 prompt 派生，仍是可读标题）
            task_name = (getattr(task, "name", "") or "") or (
                conversations[0].name or ""
            )
            dates: OrderedDict[str, dict] = OrderedDict()
            for conversation in conversations:  # 已按时间倒序
                date_key = _business_date_key(conversation.created_at, tz)
                bucket = dates.get(date_key)
                if bucket is None:
                    dates[date_key] = {
                        "date": date_key,
                        "count": 1,
                        # 该天最近一条（列表已倒序，首见即最近）
                        "latest_conversation_id": str(conversation.id),
                    }
                    continue
                bucket["count"] += 1
            run_count, last_run_started_at = run_stats.get(
                task_id, (len(conversations), None)
            )
            results.append(
                {
                    "schedule_task_id": task_id,
                    "task_name": task_name,
                    "trigger_type": conversations[0].schedule_trigger_type or "",
                    "cron_humanized": (getattr(task, "cron_humanized", "") or ""),
                    # 结构化调度字段：前端按当前语言格式化频率
                    # （cron_humanized 是后端中文，英文界面会残留中文）
                    "interval_config": dict(
                        getattr(task, "interval_config", None) or {}
                    ),
                    "run_at": (
                        datetime_to_timestamp(getattr(task, "run_at", None))
                        if getattr(task, "run_at", None) is not None
                        else None
                    ),
                    "enabled": bool(
                        task is not None
                        and getattr(task, "enabled", False)
                        and getattr(task, "status", "") == ScheduleTaskStatus.ACTIVE.value
                    ),
                    "task_deleted": task is None,
                    "run_count": run_count,
                    "last_run_at": datetime_to_timestamp(
                        last_run_started_at or conversations[0].created_at
                    ),
                    "dates": list(dates.values()),
                }
            )
        return results

    def list_schedule_group_runs(
        self,
        account: Account,
        schedule_task_id: UUID,
        *,
        date: str = "",
        limit: int = 100,
    ) -> list[dict]:
        """某任务（可选某一天）的执行明细：每次执行一条，含问/答摘要与会话 id。

        会话 id 是**进入该次执行上下文的入口**（前端点进去即可读历史、继续对话）。
        ``date`` 为空时返回该任务最近若干次执行；给定 ``date``（``YYYY-MM-DD``，
        业务时区）时只返回当天。
        """
        filters = [
            Conversation.created_by == account.id,
            Conversation.invoke_from == InvokeFrom.SCHEDULE.value,
            Conversation.schedule_task_id == schedule_task_id,
            Conversation.is_deleted == False,
        ]
        conversations = (
            self.db.session.query(Conversation)
            .filter(*filters)
            .order_by(desc(Conversation.created_at))
            .limit(max(1, min(limit * 5, 2000)))
            .all()
        )
        if not conversations:
            return []

        tz = _schedule_business_timezone()
        wanted = str(date or "").strip()
        if wanted:
            conversations = [
                item
                for item in conversations
                if _business_date_key(item.created_at, tz) == wanted
            ][:limit]
        else:
            conversations = conversations[:limit]
        if not conversations:
            return []

        # 批量取每个会话的最新一条消息（问 + 答摘要），避免 N+1
        conversation_ids = [item.id for item in conversations]
        messages = (
            self.db.session.query(Message)
            .filter(
                Message.conversation_id.in_(conversation_ids),
                Message.status.in_([MessageStatus.STOP.value, MessageStatus.NORMAL.value]),
                Message.is_deleted == False,
            )
            .order_by(desc(Message.created_at))
            .all()
        )
        latest_by_conversation: dict[str, Message] = {}
        for message in messages:
            latest_by_conversation.setdefault(str(message.conversation_id), message)

        results = []
        for conversation in conversations:
            message = latest_by_conversation.get(str(conversation.id))
            results.append(
                {
                    "conversation_id": str(conversation.id),
                    "name": conversation.name,
                    "created_at": datetime_to_timestamp(conversation.created_at),
                    "human_message": (getattr(message, "query", "") or "")[:200],
                    "ai_message": (getattr(message, "answer", "") or "")[:200],
                }
            )
        return results

    def get_message(self, message_id: UUID, account: Account) -> Message:
        """根据传递的消息id+账号，获取指定的消息"""
        # 1.根据message_id查询消息记录
        message = self.get(Message, message_id)
        if (
                not message
                or message.created_by != account.id
                or message.is_deleted
        ):
            raise NotFoundException("该消息不存在或被删除，请核实后重试")

        # 2.校验通过返回消息
        return message

    def get_conversation_messages_with_page(
            self,
            conversation_id: UUID,
            req: GetConversationMessagesWithPageReq,
            account: Account,
    ) -> tuple[list[Message], Paginator]:
        """根据传递的会话id+请求数据 获取当前账号下该会话的消息分页列表数据"""
        # 1.获取会话并校验权限
        conversation = self.get_conversation(conversation_id, account)

        # 2.构建分页器并设置过滤条件（分页口径与 async/路由统一）
        current_page, page_size = self._normalize_page_request(
            req, default_page_size=20, max_page_size=50
        )
        paginator = Paginator(db=self.db, req=req)
        paginator.current_page = current_page
        paginator.page_size = page_size
        filters = [
            Message.conversation_id == conversation_id,
            Message.status.in_([MessageStatus.STOP.value, MessageStatus.NORMAL.value]),
            # 不要求 answer 非空：运行中的会话必须能立刻看到用户消息（与 async 版一致）
            Message.is_deleted == False,
        ]

        created_at_value = self._request_field(req, "created_at", 0)
        if created_at_value:
            # 必须用 naive UTC：DB 列是 timestamp without time zone，
            # aware datetime 在 asyncpg 下比较会直接抛异常。
            filters.append(
                Message.created_at <= self._normalize_created_at_cursor(created_at_value)
            )

        last_id = self._normalize_last_id(self._request_field(req, "last_id", None))
        if last_id is not None:
            cursor_created_at = (
                self.db.session.query(Message.created_at)
                .filter(
                    Message.id == last_id,
                    Message.conversation_id == conversation_id,
                    Message.is_deleted == False,
                )
                .scalar()
            )
            if cursor_created_at is None:
                raise ValidateErrorException("消息游标不存在，请刷新会话后重试")
            filters.append(self._last_id_filter(last_id, cursor_created_at))

        # 3.先分页查询ID列表
        paginated_ids = paginator.paginate(
            self.db.session.query(Message.id)
            .filter(*filters)
            .order_by(desc(Message.created_at), desc(Message.id))
        )

        normalized_ids = self._normalize_paginated_ids(paginated_ids)
        if not normalized_ids:
            return [], paginator

        # 4.再根据ID查询完整的消息及其关联内容
        messages = (
            self.db.session.query(Message)
            .options(selectinload(Message.agent_thoughts))
            .filter(Message.id.in_(normalized_ids))
            .order_by(desc(Message.created_at), desc(Message.id))
            .all()
        )

        # 5.批量补当前账号的评价（评价卡片「已评价 N 星」依赖它）
        from internal.service.message_feedback_service import attach_feedback

        attach_feedback(self.db.session, account_id=getattr(account, "id", None), messages=messages)

        return messages, paginator

    async def get_conversation_messages_with_page_async(
        self,
        conversation_id: UUID,
        req: GetConversationMessagesWithPageReq,
        account: Account,
    ) -> tuple[list[Message], Paginator]:
        """异步版本：async session 直查会话消息分页，不占用工作线程。

        async 数据库未启用时降级到同步实现（asyncio.to_thread 线程池执行），
        保证在任何部署形态下都可用。
        """
        session = async_db.session_factory()
        if session is None:
            return await to_thread_in_app_context(
                self.get_conversation_messages_with_page,
                conversation_id,
                req,
                account,
            )

        current_page, page_size = self._normalize_page_request(
            req, default_page_size=20, max_page_size=50
        )

        async with session as session:
            # 1.获取会话并校验权限
            conversation = await session.scalar(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    Conversation.created_by == account.id,
                    ~Conversation.is_deleted,
                )
            )
            if conversation is None:
                raise NotFoundException("该会话不存在或被删除 请核实后重试")

            # 2.构建过滤条件
            filters = [
                Message.conversation_id == conversation_id,
                Message.status.in_(
                    [MessageStatus.STOP.value, MessageStatus.NORMAL.value]
                ),
                # 不要求 answer 非空：用户刚发出、仍在生成的消息此时 answer 为空。
                # 过滤掉会让「从任务卡/会话列表点进运行中的会话」看到空界面
                # （2026-11-22 组件窗口实测：点任务卡进去仍是「说一句话开始」）。
                Message.is_deleted == False,
            ]
            created_at_value = self._request_field(req, "created_at", 0)
            if created_at_value:
                filters.append(
                    Message.created_at
                    <= self._normalize_created_at_cursor(created_at_value)
                )

            last_id = self._normalize_last_id(
                self._request_field(req, "last_id", None)
            )
            if last_id is not None:
                cursor_created_at = await session.scalar(
                    select(Message.created_at).where(
                        Message.id == last_id,
                        Message.conversation_id == conversation_id,
                        Message.is_deleted == False,
                    )
                )
                if cursor_created_at is None:
                    raise ValidateErrorException("消息游标不存在，请刷新会话后重试")
                filters.append(self._last_id_filter(last_id, cursor_created_at))

            # 3.查询总数
            total = (
                await session.scalar(
                    select(func.count()).select_from(Message).where(*filters)
                )
            ) or 0

            # 4.分页查询完整消息（含 agent_thoughts 预加载）
            messages = list(
                (
                    await session.scalars(
                        select(Message)
                        .options(selectinload(Message.agent_thoughts))
                        .where(*filters)
                        .order_by(desc(Message.created_at), desc(Message.id))
                        .offset((current_page - 1) * page_size)
                        .limit(page_size)
                    )
                ).all()
            )

            # 5.批量补当前账号的评价（async session 关闭前查询；格式与同步路径同源）
            if messages:
                from internal.model import MessageFeedback
                from internal.service.message_feedback_service import feedback_payload

                rows = (
                    await session.scalars(
                        select(MessageFeedback).where(
                            MessageFeedback.account_id == account.id,
                            MessageFeedback.message_id.in_([item.id for item in messages]),
                        )
                    )
                ).all()
                mapping = {str(row.message_id): feedback_payload(row) for row in rows}
                for item in messages:
                    item.feedback = mapping.get(str(item.id))

        paginator = Paginator(db=self.db)
        paginator.current_page = current_page
        paginator.page_size = page_size
        paginator.total_record = total
        paginator.total_page = math.ceil(total / page_size) if total else 0
        return messages, paginator

    def compact_conversation(
        self,
        conversation_id: UUID,
        account: Account,
        *,
        instructions: str | None = None,
    ) -> dict:
        """手动压缩当前会话（写入一条 manual 段）。"""
        self.get_conversation(conversation_id, account)
        from internal.service.context_segment_service import ContextSegmentService

        result = ContextSegmentService(db=self.db).maybe_close_after_turn(
            conversation_id,
            force=True,
            trigger="manual",
            custom_instructions=instructions,
        )
        if not result:
            raise ValidateErrorException("当前没有可压缩的新消息")
        return result

    def delete_conversation(
        self,
        conversation_id: UUID,
        account: Account,
        *,
        retention_days: int | None = None,
        agent_id=None,
    ) -> Conversation:
        """根据传递的会话id+账号删除指定的会话记录（软删除 + 入回收站）"""
        # 1.获取会话记录并校验权限
        conversation = self.get_conversation(conversation_id, account)

        # 2.如果删除的是当前活跃会话，则同步清理账号/应用指针
        if (
            conversation.invoke_from == InvokeFrom.ASSISTANT_AGENT.value
            and account.assistant_agent_conversation_id == conversation.id
        ):
            self.update(account, assistant_agent_conversation_id=None)
        elif conversation.invoke_from == InvokeFrom.DEBUGGER.value and conversation.app_id:
            app = self.get(App, conversation.app_id)
            if app and app.account_id == account.id and app.debug_conversation_id == conversation.id:
                self.update(app, debug_conversation_id=None)

        # 3.更新会话的删除状态
        self.update(conversation, is_deleted=True)
        self._clear_cached_conversation_name(conversation_id)

        # 4.进入平台回收站（软删除模式：数据保留，恢复时翻转 is_deleted；
        #    留存期到期由回收站 purge 物理清理会话与消息）
        try:
            from internal.service.recycle_bin_service import RecycleBinService

            RecycleBinService().delete_resource(
                resource_type="conversation",
                resource_id=conversation.id,
                resource_key=str(conversation.id),
                resource_name=conversation.name or "未命名会话",
                deleted_by=str(account.id),
                deleted_by_type="user",
                retention_days=retention_days,
                agent_id=agent_id,
            )
        except Exception:
            logger.warning("会话入回收站失败 id=%s", conversation_id, exc_info=True)

        return conversation

    def batch_delete_conversations(
        self,
        conversation_ids: list[UUID],
        account: Account,
        *,
        retention_days: int | None = None,
    ) -> dict:
        """批量删除会话（逐个复用 `delete_conversation`，保证清理口径一致）。

        复用单条删除而不是写一条 SQL：活跃会话指针清理、会话名缓存清理、
        回收站登记这三件事都在单条链路里，批量走同一入口才不会漏。

        权限与容错：只删除当前账号自己的会话；不存在 / 已删除 / 无权访问的
        id 跳过并在 `failed_ids` 中返回，不因单个失败中断整批。
        """
        if not conversation_ids:
            raise ValidateErrorException("请选择要删除的会话")
        if len(conversation_ids) > 200:
            raise ValidateErrorException("单次最多删除 200 个会话")

        deleted_ids: list[str] = []
        failed_ids: list[str] = []
        seen: set[UUID] = set()
        for conversation_id in conversation_ids:
            if conversation_id in seen:
                continue
            seen.add(conversation_id)
            try:
                self.delete_conversation(
                    conversation_id,
                    account,
                    retention_days=retention_days,
                )
            except NotFoundException:
                failed_ids.append(str(conversation_id))
                continue
            deleted_ids.append(str(conversation_id))

        return {"deleted_count": len(deleted_ids), "failed_ids": failed_ids}

    def delete_message(self, conversation_id: UUID, message_id: UUID, account: Account) -> Message:
        """根据传递的会话id+消息id删除指定的消息记录"""
        # 1.获取会话记录并校验权限
        conversation = self.get_conversation(conversation_id, account)

        # 2.获取消息并校验权限
        message = self.get_message(message_id, account)

        # 3.判断消息和会话是否关联
        if conversation.id != message.conversation_id:
            raise NotFoundException("该会话下不存在该消息，请核实后重试")

        # 4.校验通过修改消息is_deleted属性标记删除
        self.update(message, is_deleted=True)

        return message

    def update_conversation(self, conversation_id: UUID, account: Account, **kwargs) -> Conversation:
        """根据传递的会话id+账号+kwargs更新会话信息"""
        # 1.获取会话记录并校验权限
        conversation = self.get_conversation(conversation_id, account)

        # 2.更新会话信息
        self.update(conversation, **kwargs)

        return conversation

    @staticmethod
    def _search_contains(text: str | None, query_lower: str) -> bool:
        """判断文本是否包含搜索词"""
        return bool(text) and query_lower in text.lower()

    @classmethod
    def _extract_search_snippet(cls, text: str | None, query_lower: str, max_chars: int = 240) -> str:
        """提取命中搜索词的消息片段，优先保留完整行以兼容 markdown 预览"""
        if not text:
            return ""

        content = str(text).strip()
        if not content:
            return ""

        if not cls._search_contains(content, query_lower):
            return content if len(content) <= max_chars else content[:max_chars].rstrip() + "..."

        lines = content.splitlines()
        if len(lines) > 1:
            for index, line in enumerate(lines):
                if not cls._search_contains(line, query_lower):
                    continue

                start_line = max(0, index - 1)
                end_line = min(len(lines), index + 2)
                snippet = "\n".join(lines[start_line:end_line]).strip()
                if snippet and len(snippet) <= max_chars:
                    prefix = "...\n" if start_line > 0 else ""
                    suffix = "\n..." if end_line < len(lines) else ""
                    return f"{prefix}{snippet}{suffix}".strip()
                break

        keyword_index = content.lower().find(query_lower)
        context_size = max(80, (max_chars - len(query_lower)) // 2)
        start = max(0, keyword_index - context_size)
        end = min(len(content), keyword_index + len(query_lower) + context_size)
        snippet = content[start:end].strip()

        prefix = "..." if start > 0 else ""
        suffix = "..." if end < len(content) else ""
        return f"{prefix}{snippet}{suffix}"

    @staticmethod
    def _dedupe_match_fields(fields_list: list[str]) -> list[str]:
        """保持顺序去重搜索命中字段"""
        deduped_fields = []
        seen_fields = set()
        for field in fields_list:
            if field in seen_fields:
                continue
            seen_fields.add(field)
            deduped_fields.append(field)
        return deduped_fields

    def search_conversations(self, account: Account, query: str, limit: int = 50) -> list[dict]:
        """搜索会话及其消息内容"""
        safe_limit = max(1, min(limit, 100))

        # 1.如果查询为空，返回最近会话
        if not query or not query.strip():
            return self.get_recent_conversations(account, safe_limit)

        query_lower = query.strip().lower()

        # 2a. DB 侧 ILIKE 预过滤命中消息（配合 message.query/answer 的
        # pg_trgm GIN 索引，中缀检索无需把全量消息载入内存）。
        # 通配符 %/_ 做转义，避免用户输入被误当 SQL 模式。
        escaped_like = (
            query_lower.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        like_pattern = f"%{escaped_like}%"
        hit_messages = (
            self.db.session.query(Message)
            .filter(
                Message.created_by == account.id,
                Message.invoke_from.in_(
                    [
                        InvokeFrom.ASSISTANT_AGENT.value,
                        InvokeFrom.DEBUGGER.value,
                        # 定时任务会话不进搜索结果（与最近列表一致，改按任务聚合）
                    ]
                ),
                Message.status.in_([MessageStatus.STOP.value, MessageStatus.NORMAL.value]),
                Message.answer != "",
                ~Message.is_deleted,
                or_(
                    Message.query.ilike(like_pattern, escape="\\"),
                    Message.answer.ilike(like_pattern, escape="\\"),
                ),
            )
            .order_by(desc(Message.created_at))
            .limit(safe_limit * 20)
            .all()
        )

        # 2b. 每会话"最新一条"用于预览时间戳/排序（按命中会话或最近 N 条）。
        # 仅需在 hit_messages 涉及的会话范围内补充其最新消息；无命中时回退最近消息。
        hit_conversation_ids = {
            getattr(m, "conversation_id", None)
            for m in hit_messages
            if getattr(m, "conversation_id", None) is not None
        }
        latest_messages = (
            self.db.session.query(Message)
            .filter(
                Message.created_by == account.id,
                Message.invoke_from.in_(
                    [
                        InvokeFrom.ASSISTANT_AGENT.value,
                        InvokeFrom.DEBUGGER.value,
                        # 定时任务会话不进搜索结果（与最近列表一致，改按任务聚合）
                    ]
                ),
                Message.status.in_([MessageStatus.STOP.value, MessageStatus.NORMAL.value]),
                Message.answer != "",
                ~Message.is_deleted,
            )
            .order_by(desc(Message.created_at))
            .limit(max(safe_limit * 3, 60))
            .all()
        )

        # 3.收集每个会话的最新消息以及真正命中的消息片段
        latest_message_by_conversation: dict[UUID, Message] = {}
        matched_message_by_conversation: dict[UUID, dict[str, Any]] = {}
        # 命中消息优先补充进 latest 字典（保证命中会话一定出现在结果里）
        for message in hit_messages:
            conversation_id = getattr(message, "conversation_id", None)
            if conversation_id is None:
                continue
            if conversation_id not in latest_message_by_conversation:
                latest_message_by_conversation[conversation_id] = message

            matched_fields = []
            if self._search_contains(message.query, query_lower):
                matched_fields.append("human_message")
            if self._search_contains(message.answer, query_lower):
                matched_fields.append("ai_message")

            if not matched_fields or message.conversation_id in matched_message_by_conversation:
                continue

            matched_message_by_conversation[message.conversation_id] = {
                "message": message,
                "matched_fields": matched_fields,
                "human_message": self._extract_search_snippet(message.query, query_lower)
                if "human_message" in matched_fields else "",
                "ai_message": self._extract_search_snippet(message.answer, query_lower)
                if "ai_message" in matched_fields else "",
            }
        # 用最近消息填充 latest（仅补尚未收录的会话，保持原 preview 语义）
        for message in latest_messages:
            conversation_id = getattr(message, "conversation_id", None)
            if conversation_id is None:
                continue
            if conversation_id not in latest_message_by_conversation:
                latest_message_by_conversation[conversation_id] = message

        # 4.查询账号会话，统一判断标题/应用/助手/消息命中
        conversations = (
            self.db.session.query(Conversation)
            .filter(
                Conversation.created_by == account.id,
                ~Conversation.is_deleted,
            )
            .all()
        )

        if not conversations:
            return []

        # 5.为调试会话批量查询应用信息，以及为assistant_agent查询应用名称
        app_ids = {
            message.app_id
            for message in latest_message_by_conversation.values()
            if message.invoke_from == InvokeFrom.DEBUGGER.value and message.app_id is not None
        }

        # 注：同 `get_recent_conversations`，这里曾把 env `ASSISTANT_AGENT_ID`
        # 加进 app_ids —— 组装时 assistant_agent 分支用常量名、不查 app_map，
        # 属死富化且该 env 值在生产是悬空 id，已随幽灵 app 根治删除。

        apps = (
            self.db.session.query(App)
            .filter(App.id.in_(app_ids))
            .all()
            if app_ids
            else []
        )
        app_map = {app.id: app for app in apps}

        # 6.组装响应列表，human_message/ai_message 仅返回真正命中的 QA 片段
        results = []
        for conversation in conversations:
            latest_message = latest_message_by_conversation.get(conversation.id)
            matched_message_entry = matched_message_by_conversation.get(conversation.id)
            preview_message = matched_message_entry["message"] if matched_message_entry else latest_message
            # 定时任务会话不进搜索结果（查询侧已排除），故不再有 "schedule" 分支
            source_type = (
                "assistant_agent"
                if latest_message is None or latest_message.invoke_from == InvokeFrom.ASSISTANT_AGENT.value
                else "app_debugger"
            )
            app_id = ""
            app_name = ""
            agent_name = ""
            is_active = False

            if source_type == "app_debugger" and latest_message is not None:
                app = app_map.get(latest_message.app_id)
                if not app:
                    continue
                app_id = str(app.id)
                app_name = app.name
                is_active = app.debug_conversation_id == conversation.id
            elif source_type == "assistant_agent":
                agent_name = ASSISTANT_AGENT_DISPLAY_NAME
                is_active = account.assistant_agent_conversation_id == conversation.id

            matched_fields = []
            if self._search_contains(conversation.name, query_lower):
                matched_fields.append("name")
            if self._search_contains(app_name, query_lower):
                matched_fields.append("app_name")
            if self._search_contains(agent_name, query_lower):
                matched_fields.append("agent_name")
            if matched_message_entry:
                matched_fields.extend(matched_message_entry["matched_fields"])

            matched_fields = self._dedupe_match_fields(matched_fields)
            if not matched_fields:
                continue

            preview_timestamp_source = preview_message.created_at if preview_message else conversation.created_at

            results.append(
                {
                    "id": str(conversation.id),
                    "name": conversation.name,
                    "source_type": source_type,
                    "invoke_from": conversation.invoke_from
                    or (preview_message.invoke_from if preview_message else ""),
                    "app_id": app_id,
                    "app_name": app_name,
                    "agent_name": agent_name,
                    "message_id": str(preview_message.id) if preview_message and preview_message.id else "",
                    "is_active": is_active,
                    "is_pinned": bool(getattr(conversation, "is_pinned", False)),
                    "human_message": matched_message_entry["human_message"] if matched_message_entry else "",
                    "ai_message": matched_message_entry["ai_message"] if matched_message_entry else "",
                    "matched_fields": matched_fields,
                    "latest_message_at": datetime_to_timestamp(preview_timestamp_source),
                    "created_at": datetime_to_timestamp(conversation.created_at),
                }
            )

        results.sort(key=lambda item: item["latest_message_at"], reverse=True)
        return results[:safe_limit]
