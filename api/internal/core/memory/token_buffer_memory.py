from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from langchain_core.messages import AnyMessage, AIMessage, HumanMessage, trim_messages
from sqlalchemy import desc

from internal.core.language_model.entities.model_entity import BaseLanguageModel
from internal.entity.conversation_entity import MessageStatus
from internal.model import Conversation, Message
from pkg.sqlalchemy import SQLAlchemy

if TYPE_CHECKING:
    from internal.service.language_model_service import LanguageModelService


# 不声明 @inject：本组件的依赖（conversation / model_instance / language_model_service）
# 都是**运行态对象**，由调用方（各 service 的会话链路）手工构造传入，不存在也不应有
# injector.get(TokenBufferMemory) 的构造路径；早前误加 @inject 会让 injector 把
# `language_model_service: Any` 当作注入点（injector 不支持 Any 注入，DI 构造必然
# TypeError）——去掉注解声明即消除该隐患。守卫：test_di_annotation_guard.py。
@dataclass
class TokenBufferMemory:
    """近期原文读取与裁剪（摘要/压缩已收口到 ContextOrchestrator）。"""
    db: SQLAlchemy
    conversation: Conversation = None
    model_instance: BaseLanguageModel = None
    language_model_service: Any = None

    RECENT_MESSAGE_LIMIT: ClassVar[int] = 20
    GUARANTEED_USER_MESSAGE_TAIL: ClassVar[int] = 3

    # 历史图片回放上限（张）：上游（如 opencode 网关）对单请求图片数有硬限制
    # （实测 400 "Too many images in request: 72 > 64"）。历史消息里的图片若不设上限，
    # 会话越长每轮带图越多，最终必然让**所有**请求失败——用户只是多发了几张图，
    # 整个对话就废了。故只回放最近的历史图片，且总量封顶（给本轮图片与系统注入留余量）。
    MAX_HISTORY_IMAGES: ClassVar[int] = 8

    def _fallback_token_counter(self, messages: list[AnyMessage]) -> int:
        """统一走 ``token_estimate``：正文 + reasoning + tool call 输入一起估算。"""
        from internal.core.memory.token_estimate import estimate_messages_tokens

        return estimate_messages_tokens(messages)

    def extract_recent(self, conversation_id, limit: int | None = RECENT_MESSAGE_LIMIT) -> list[AnyMessage]:
        """取最近消息。

        `limit=None` 表示不限制条数（append-only）：只靠分段摘要切分，不再用固定
        条数滑动窗口；上下文预算由 ``ContextOrchestrator._trim_recent_messages``
        统一裁剪。固定条数窗口会让长会话每轮从头部丢消息，前缀持续错位，provider
        的前缀缓存无法跨轮命中。
        """
        query = self.db.session.query(Message).filter(
            Message.conversation_id == conversation_id,
            Message.answer != "",
            Message.is_deleted == False,
            Message.status.in_([MessageStatus.NORMAL, MessageStatus.STOP, MessageStatus.TIMEOUT]),
        )
        if limit is not None and int(limit) > 0:
            query = query.limit(int(limit))
        messages = query.order_by(desc("created_at")).all()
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
        limit: int | None = RECENT_MESSAGE_LIMIT,
    ) -> list[AnyMessage]:
        """取某个分段边界之后的消息（用于分段摘要后的近期原文）。

        `limit=None` 表示取边界之后的全部消息（append-only），预算统一由
        ``ContextOrchestrator`` 裁剪，避免固定条数窗口导致前缀逐轮后移。
        """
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
        if limit is not None and int(limit) > 0:
            query = query.limit(int(limit))
        messages = query.order_by(Message.created_at.asc()).all()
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

    def _trim_recent_messages(self, messages: list[AnyMessage], max_tokens: int) -> list[AnyMessage]:
        if not messages:
            return []
        protected = self._protected_user_suffix(
            messages, self.GUARANTEED_USER_MESSAGE_TAIL
        )
        protected_tokens = self._fallback_token_counter(protected)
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
