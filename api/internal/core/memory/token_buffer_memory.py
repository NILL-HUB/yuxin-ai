import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from langchain_core.messages import AnyMessage, AIMessage, HumanMessage, trim_messages
from sqlalchemy import desc, func

from internal.core.language_model.entities.model_entity import BaseLanguageModel
from internal.entity.conversation_entity import MessageStatus
from internal.model import Conversation, Message
from pkg.sqlalchemy import SQLAlchemy
import tiktoken

if TYPE_CHECKING:
    from internal.service.language_model_service import LanguageModelService

logger = logging.getLogger(__name__)


# 不声明 @inject：本组件的依赖（conversation / model_instance / language_model_service）
# 都是**运行态对象**，由调用方（各 service 的会话链路）手工构造传入，不存在也不应有
# injector.get(TokenBufferMemory) 的构造路径；早前误加 @inject 会让 injector 把
# `language_model_service: Any` 当作注入点（injector 不支持 Any 注入，DI 构造必然
# TypeError）——去掉注解声明即消除该隐患。守卫：test_di_annotation_guard.py。
@dataclass
class TokenBufferMemory:
    """基于token计数的缓冲记忆组件，提供三层混合上下文管理策略"""
    db: SQLAlchemy
    conversation: Conversation = None
    model_instance: BaseLanguageModel = None
    language_model_service: Any = None

    RECENT_MESSAGE_LIMIT: ClassVar[int] = 20
    DISTANT_SUMMARY_TOKENS: ClassVar[int] = 1000
    CONTEXT_TOKEN_RATIO: ClassVar[float] = 0.4
    DEFAULT_MODEL_MAX_TOKENS: ClassVar[int] = 8192
    GUARANTEED_USER_MESSAGE_TAIL: ClassVar[int] = 3

    # 智能压缩开关：超预算时优先用 LLM 压缩早期消息，而非直接丢弃
    ENABLE_SMART_COMPRESSION: ClassVar[bool] = True

    # 历史图片回放上限（张）：上游（如 opencode 网关）对单请求图片数有硬限制
    # （实测 400 "Too many images in request: 72 > 64"）。历史消息里的图片若不设上限，
    # 会话越长每轮带图越多，最终必然让**所有**请求失败——用户只是多发了几张图，
    # 整个对话就废了。故只回放最近的历史图片，且总量封顶（给本轮图片与系统注入留余量）。
    MAX_HISTORY_IMAGES: ClassVar[int] = 8

    def _fallback_token_counter(self, messages: list[AnyMessage]) -> int:
        """统一走 ``token_estimate``：正文 + reasoning + tool call 输入一起估算。"""
        from internal.core.memory.token_estimate import estimate_messages_tokens

        return estimate_messages_tokens(messages)

    def build_context(
        self,
        conversation_id,
        current_query: str,
        account,
        *,
        token_budget: int | None = None,
        summary_budget: int | None = None,
    ) -> dict:
        conversation = self._get_conversation(conversation_id)
        recent_messages = self.extract_recent(conversation_id)
        distant_summary = self.get_distant_summary(conversation)

        total_budget = token_budget or self._get_total_token_budget()
        summary_tokens = summary_budget or self.DISTANT_SUMMARY_TOKENS
        recent_budget = max(total_budget - summary_tokens, 0)

        # 智能压缩：超预算时优先用 LLM 压缩早期消息，避免直接丢弃关键信息
        if self.ENABLE_SMART_COMPRESSION and recent_messages:
            recent_messages, compressed_summary = self._smart_compress(
                recent_messages, recent_budget
            )
            if compressed_summary:
                distant_summary = (
                    f"{compressed_summary}\n{distant_summary}".strip()
                    if distant_summary
                    else compressed_summary
                )

        recent_messages = self._trim_recent_messages(recent_messages, recent_budget)
        # 摘要按「旧段 → 新段 → 当前 summary」拼接，超长时必须保留**尾部**
        # （最新 summary）；旧实现保留头部会把最新上下文丢掉（2026-10-29 修复）。
        distant_summary = self._truncate_text_to_tokens(
            distant_summary, summary_tokens, keep_tail=True
        )

        combined_token_count = (
            self._count_messages_tokens(recent_messages)
            + self._count_text_tokens(distant_summary)
        )

        return {
            "recent_messages": recent_messages,
            "distant_summary": distant_summary,
            "combined_token_count": combined_token_count,
        }

    def extract_recent(self, conversation_id) -> list[AnyMessage]:
        messages = self.db.session.query(Message).filter(
            Message.conversation_id == conversation_id,
            Message.answer != "",
            Message.is_deleted == False,
            Message.status.in_([MessageStatus.NORMAL, MessageStatus.STOP, MessageStatus.TIMEOUT]),
        ).order_by(desc("created_at")).limit(self.RECENT_MESSAGE_LIMIT).all()
        messages = list(reversed(messages))

        # 历史图片预算按「由新到旧」分配：越近的图越可能被用户指代（"刚才那张"）。
        # messages 为时间正序，故从尾部往前分配；预算耗尽后的旧消息只带文本。
        image_budgets = self._allocate_history_image_budgets(messages)
        prompt_messages: list[AnyMessage] = []
        for index, message in enumerate(messages):
            history_images = image_budgets.get(index, [])
            if self.model_instance is not None:
                prompt_messages.extend([
                    self.model_instance.convert_to_human_message(message.query, history_images),
                    AIMessage(content=message.answer),
                ])
            else:
                prompt_messages.extend([
                    HumanMessage(content=message.query),
                    AIMessage(content=message.answer),
                ])
        return prompt_messages

    def extract_recent_after(
        self,
        conversation_id,
        after_message_id=None,
        limit: int | None = None,
    ) -> list[AnyMessage]:
        """取某个分段边界之后的消息（用于分段摘要后的近期原文）。"""
        limit = max(1, int(limit or self.RECENT_MESSAGE_LIMIT))
        query = self.db.session.query(Message).filter(
            Message.conversation_id == conversation_id,
            Message.answer != "",
            Message.is_deleted == False,
            Message.status.in_([MessageStatus.NORMAL, MessageStatus.STOP, MessageStatus.TIMEOUT]),
        )
        if after_message_id:
            boundary = (
                self.db.session.query(Message.created_at)
                .filter(Message.id == after_message_id)
                .first()
            )
            if boundary is not None:
                query = query.filter(Message.created_at > boundary[0])
        messages = query.order_by(Message.created_at.asc()).limit(limit).all()
        image_budgets = self._allocate_history_image_budgets(messages)
        prompt_messages: list[AnyMessage] = []
        for index, message in enumerate(messages):
            history_images = image_budgets.get(index, [])
            if self.model_instance is not None:
                prompt_messages.extend([
                    self.model_instance.convert_to_human_message(message.query, history_images),
                    AIMessage(content=message.answer),
                ])
            else:
                prompt_messages.extend([
                    HumanMessage(content=message.query),
                    AIMessage(content=message.answer),
                ])
        return prompt_messages

    def _allocate_history_image_budgets(self, messages: list[Any]) -> dict[int, list[str]]:
        """按「由新到旧」把历史图片预算分配给各条消息，返回 {消息下标: 要带的图片}。

        单一实现：`extract_recent` 与 `get_history_prompt_messages` 共用同一口径，
        避免两条路径各写一套预算逻辑（历史缺陷：图片数无上限 → 上游 400 整轮失败）。
        """
        budgets: dict[int, list[str]] = {}
        remaining = self.MAX_HISTORY_IMAGES
        for index in range(len(messages) - 1, -1, -1):
            if remaining <= 0:
                break
            raw_images = [url for url in (getattr(messages[index], "image_urls", None) or []) if url]
            if not raw_images:
                continue
            attached = raw_images[:remaining]
            budgets[index] = attached
            remaining -= len(attached)
        return budgets

    def get_distant_summary(self, conversation) -> str:
        """历史摘要 + 事实台账（统一从分段服务读取）。"""
        if conversation is None:
            return ""
        try:
            from internal.service.context_segment_service import (
                ContextSegmentService,
            )

            return ContextSegmentService(db=self.db).context_text(
                conversation.id, max_tokens=self.DISTANT_SUMMARY_TOKENS
            )
        except Exception:
            logger.debug("读取分段摘要失败，返回空摘要", exc_info=True)
            return ""

    def get_history_prompt_messages(
            self,
            max_token_limit: int = 2000,
            message_limit: int = 10,
    ) -> list[AnyMessage]:
        if self.conversation is None:
            return []

        messages = self.db.session.query(Message).filter(
            Message.conversation_id == self.conversation.id,
            Message.answer != "",
            Message.is_deleted == False,
            Message.status.in_([MessageStatus.NORMAL, MessageStatus.STOP, MessageStatus.TIMEOUT]),
        ).order_by(desc("created_at")).limit(message_limit).all()
        messages = list(reversed(messages))

        prompt_messages = []
        image_budgets = self._allocate_history_image_budgets(messages)
        for index, message in enumerate(messages):
            prompt_messages.extend([
                self.model_instance.convert_to_human_message(
                    message.query, image_budgets.get(index, [])
                ),
                AIMessage(content=message.answer),
            ])

        try:
            return trim_messages(
                messages=prompt_messages,
                max_tokens=max_token_limit,
                token_counter=self.model_instance,
                strategy="last",
                start_on="human",
                end_on="ai",
            )
        except NotImplementedError:
            return trim_messages(
                messages=prompt_messages,
                max_tokens=max_token_limit,
                token_counter=self._fallback_token_counter,
                strategy="last",
                start_on="human",
                end_on="ai",
            )

    def _get_conversation(self, conversation_id) -> Conversation:
        return self.db.session.query(Conversation).filter(
            Conversation.id == conversation_id
        ).first()

    def _count_conversation_messages(self, conversation_id) -> int:
        return self.db.session.query(func.count(Message.id)).filter(
            Message.conversation_id == conversation_id,
            Message.is_deleted == False,
        ).scalar() or 0

    def _get_total_token_budget(self) -> int:
        """计算上下文裁剪预算：基于模型**有效输入窗口**（窗口 - 输出预留）。

        读取优先级：
        1. model_instance.metadata["context_window"]（模型池配置注入，来源 max_input_tokens）
        2. model_instance.context_window（实体属性，来源 max_input_tokens）
        3. 辅助 Agent 模型配置
        4. 内置默认值

        预算不再使用固定的 30% 窗口：先扣掉输出预留（最多 21k），再按
        ``CONTEXT_TOKEN_RATIO``（40%）取历史预算。40% 是 P0 的安全水位；
        P1 的 ContextOrchestrator 会按层分配完整预算。
        """
        max_tokens = 0
        max_output = 0
        if self.model_instance is not None:
            instance_metadata = getattr(self.model_instance, "metadata", None) or {}
            if isinstance(instance_metadata, dict):
                max_tokens = instance_metadata.get("context_window", 0) or 0
                max_output = instance_metadata.get("max_output_tokens", 0) or 0
            if not max_tokens:
                max_tokens = getattr(self.model_instance, "context_window", 0) or 0
            if not max_output:
                max_output = (
                    getattr(self.model_instance, "max_output_tokens", 0)
                    or getattr(self.model_instance, "max_tokens", 0)
                    or 0
                )
        if not max_tokens and self.language_model_service is not None:
            try:
                config = self.language_model_service.get_assistant_agent_model_config()
                max_tokens = config.get("context_window", 0) or config.get("max_tokens", 0) or 0
                max_output = max_output or config.get("max_output_tokens", 0) or 0
            except Exception:
                max_tokens = 0
        if not max_tokens:
            max_tokens = self.DEFAULT_MODEL_MAX_TOKENS

        output_reserve = min(max_output, 21000) if max_output else min(21000, max(1024, max_tokens // 4))
        effective_window = max(max_tokens - output_reserve, max_tokens // 2)
        return max(int(effective_window * self.CONTEXT_TOKEN_RATIO), 2048)

    def _smart_compress(
        self,
        messages: list[AnyMessage],
        max_tokens: int,
    ) -> tuple[list[AnyMessage], str]:
        """智能压缩：超预算时用 LLM 压缩最早的一部分消息，返回 (保留消息, 压缩摘要)。

        逐轮摊销：每轮只压缩最早约 1/3 的消息（至少 2 条），剩余消息留给后续轮次，
        避免单轮一次压缩整个历史。LLM 不可用或压缩失败时返回 (原消息, "")，
        由调用方回退到原截断逻辑。
        """
        try:
            from internal.core.memory.context_compressor import ContextCompressor

            compressor = ContextCompressor()
            token_counter = self._count_messages_tokens
            batch = max(2, len(messages) // 3)
            prefix, rest = messages[:batch], messages[batch:]
            compressed_prefix, summary = compressor.compress_messages(
                prefix, max_tokens, token_counter
            )
            if not compressed_prefix:
                return list(rest), summary
            return list(compressed_prefix) + list(rest), summary
        except Exception:
            logger.warning("智能压缩初始化失败，回退到原截断逻辑", exc_info=True)
            return messages, ""

    def _trim_recent_messages(self, messages: list[AnyMessage], max_tokens: int) -> list[AnyMessage]:
        if not messages:
            return []
        protected = self._protected_user_suffix(
            messages, self.GUARANTEED_USER_MESSAGE_TAIL
        )
        protected_tokens = self._count_messages_tokens(protected)
        effective_max = max(max_tokens, protected_tokens)
        if self.model_instance is not None:
            try:
                return trim_messages(
                    messages=messages,
                    max_tokens=effective_max,
                    token_counter=self.model_instance,
                    strategy="last",
                    start_on="human",
                    end_on="ai",
                )
            except NotImplementedError:
                pass
        trimmed = trim_messages(
            messages=messages,
            max_tokens=effective_max,
            token_counter=self._fallback_token_counter,
            strategy="last",
            start_on="human",
            end_on="ai",
        )
        human_count = sum(
            1 for message in trimmed if isinstance(message, HumanMessage)
        )
        if human_count < self.GUARANTEED_USER_MESSAGE_TAIL:
            return protected
        return trimmed

    @classmethod
    def _protected_user_suffix(
        cls,
        messages: list[AnyMessage],
        count: int,
    ) -> list[AnyMessage]:
        """从尾部收集至少 N 条用户消息（含对应 AI 回复）作为不可裁剪尾巴。"""
        protected: list[AnyMessage] = []
        seen = 0
        for message in reversed(messages):
            protected.insert(0, message)
            if isinstance(message, HumanMessage):
                seen += 1
                if seen >= count:
                    break
        return protected

    def _count_text_tokens(self, text: str) -> int:
        from internal.core.memory.token_estimate import estimate_text_tokens

        return estimate_text_tokens(text)

    def _count_messages_tokens(self, messages: list[AnyMessage]) -> int:
        if not messages:
            return 0
        try:
            return self._fallback_token_counter(messages)
        except Exception:
            return 0

    def _truncate_text_to_tokens(
        self, text: str, max_tokens: int, *, keep_tail: bool = False
    ) -> str:
        """按 token 截断文本；``keep_tail=True`` 时保留尾部（最新的内容）。"""
        if not text or max_tokens <= 0:
            return ""
        try:
            encoding = tiktoken.get_encoding("cl100k_base")
            tokens = encoding.encode(text)
            if len(tokens) <= max_tokens:
                return text
            kept = tokens[-max_tokens:] if keep_tail else tokens[:max_tokens]
            return encoding.decode(kept)
        except Exception:
            char_limit = max_tokens * 4
            if len(text) <= char_limit:
                return text
            return text[-char_limit:] if keep_tail else text[:char_limit]
