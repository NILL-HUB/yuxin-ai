"""消息级用户反馈：点赞/点踩（原因可选）。

职责边界：
- 本服务只做「记录 + 回填 task_episode」，不直接修改任何 Agent/工具配置；
- 一条负反馈是**待验证假设**（优先进入归因），不是修改指令；
- 按 `(account_id, message_id)` 唯一，改评覆盖同一行，`extra.history` 保留最近 5 条。

设计：docs/superpowers/plans/2026-10-24-quality-feedback-and-attribution-p1.md
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from injector import inject

from internal.exception import NotFoundException
from internal.model import Message, MessageFeedback
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

FEEDBACK_POSITIVE = "positive"
FEEDBACK_NEGATIVE = "negative"
FEEDBACK_RATINGS = frozenset({FEEDBACK_POSITIVE, FEEDBACK_NEGATIVE})
# 点踩原因枚举（前端 chips）；不选也可提交
FEEDBACK_REASONS = frozenset(
    {"incorrect", "incomplete", "misunderstood", "slow", "other"}
)
MAX_HISTORY = 5


@inject
@dataclass
class MessageFeedbackService(BaseService):
    db: SQLAlchemy

    def submit(
        self,
        *,
        account,
        conversation_id: UUID,
        message_id: UUID,
        rating: str,
        reason: str = "",
        comment: str = "",
    ) -> dict:
        """记录反馈并回填 task_episode；同一用户改评覆盖同一行。"""
        normalized_rating = str(rating or "").strip().lower()
        if normalized_rating not in FEEDBACK_RATINGS:
            raise ValueError("rating 必须为 positive 或 negative")
        normalized_reason = str(reason or "").strip().lower()
        if normalized_reason and normalized_reason not in FEEDBACK_REASONS:
            raise ValueError("reason 不在允许的枚举内")
        if normalized_rating == FEEDBACK_POSITIVE:
            # 正反馈不带原因，避免把「赞」也卷进归因维度
            normalized_reason = ""

        message = self._get_owned_message(account, conversation_id, message_id)
        existing = (
            self.db.session.query(MessageFeedback)
            .filter(
                MessageFeedback.account_id == account.id,
                MessageFeedback.message_id == message_id,
            )
            .first()
        )
        now = datetime.now(UTC).isoformat()
        extra = dict(getattr(existing, "extra", None) or {})
        history = list(extra.get("history") or [])
        if existing is not None:
            history.append(
                {
                    "rating": str(existing.rating or ""),
                    "reason": str(existing.reason or ""),
                    "at": now,
                }
            )
        extra["history"] = history[-MAX_HISTORY:]
        extra["updated_at"] = now

        fields = {
            "app_id": message.app_id,
            "conversation_id": conversation_id,
            "rating": normalized_rating,
            "reason": normalized_reason,
            "comment": str(comment or "")[:2000],
            "source": "message_actions",
            "extra": extra,
        }
        if existing is not None:
            self.update(existing, **fields)
            feedback = existing
        else:
            feedback = self.create(
                MessageFeedback,
                account_id=account.id,
                message_id=message_id,
                **fields,
            )

        self._apply_to_episode(
            message_id=message_id,
            rating=normalized_rating,
            reason=normalized_reason,
        )
        return {
            "message_id": str(message_id),
            "rating": normalized_rating,
            "reason": normalized_reason,
            "is_update": existing is not None,
            "feedback_id": str(getattr(feedback, "id", "") or ""),
        }

    def get_for_message(self, *, account_id: UUID, message_id: UUID) -> dict | None:
        feedback = (
            self.db.session.query(MessageFeedback)
            .filter(
                MessageFeedback.account_id == account_id,
                MessageFeedback.message_id == message_id,
            )
            .first()
        )
        if feedback is None:
            return None
        return {
            "rating": str(feedback.rating or ""),
            "reason": str(feedback.reason or ""),
            "comment": str(feedback.comment or ""),
        }

    def _get_owned_message(self, account, conversation_id: UUID, message_id: UUID) -> Message:
        message = (
            self.db.session.query(Message)
            .filter(
                Message.id == message_id,
                Message.conversation_id == conversation_id,
                Message.is_deleted.is_(False),
            )
            .first()
        )
        # 不区分「不存在」与「非本人」，避免泄露消息存在性
        if message is None or str(message.created_by) != str(account.id):
            raise NotFoundException("该消息不存在")
        return message

    def _apply_to_episode(self, *, message_id: UUID, rating: str, reason: str) -> None:
        from .task_episode_service import (
            ATTRIBUTION_RESULT_UNACCEPTABLE,
            OUTCOME_RESOLVED,
            OUTCOME_UNRESOLVED,
            TaskEpisodeService,
        )

        reaction = {
            "feedback": rating,
            "feedback_reason": reason,
            "feedback_at": datetime.now(UTC).isoformat(),
        }
        service = TaskEpisodeService(self.db)
        if rating == FEEDBACK_NEGATIVE:
            # 用户明确说不行：pending/resolved → unresolved；已判定的失败保留原归因
            service.mark_user_reaction(
                message_id=message_id,
                reaction=reaction,
                outcome=OUTCOME_UNRESOLVED,
                attribution=ATTRIBUTION_RESULT_UNACCEPTABLE,
            )
        else:
            # 用户确认解决：只有 pending 会被提升为 resolved
            service.mark_user_reaction(
                message_id=message_id,
                reaction=reaction,
                outcome=OUTCOME_RESOLVED,
                attribution="",
            )
