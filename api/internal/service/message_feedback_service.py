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
FEEDBACK_NEUTRAL = "neutral"
FEEDBACK_RATINGS = frozenset({FEEDBACK_POSITIVE, FEEDBACK_NEGATIVE, FEEDBACK_NEUTRAL})
# 点踩原因枚举（前端 chips）；不选也可提交
FEEDBACK_REASONS = frozenset(
    {"incorrect", "incomplete", "misunderstood", "slow", "other"}
)
MAX_HISTORY = 5


def feedback_payload(feedback: MessageFeedback) -> dict:
    """评价回显的唯一序列化格式（消息分页 / 单条查询共用）。"""
    return {
        "rating": str(feedback.rating or ""),
        "score": feedback.score,
        "reason": str(feedback.reason or ""),
        "comment": str(feedback.comment or ""),
    }


def attach_feedback(db_session, *, account_id, messages) -> None:
    """把当前账号对这批消息的评价挂到 `message.feedback` 上（无评价为 None）。

    消息分页的**唯一回显入口**：`/conversations/<id>/messages`（同步/异步两条路径）
    与助手消息分页都调用它，避免各写一套查询与字段格式。
    """
    if account_id is None or not messages:
        return
    ids = [getattr(item, "id", None) for item in messages]
    ids = [item for item in ids if item is not None]
    if not ids:
        return
    rows = (
        db_session.query(MessageFeedback)
        .filter(
            MessageFeedback.account_id == account_id,
            MessageFeedback.message_id.in_(ids),
        )
        .all()
    )
    mapping = {str(row.message_id): feedback_payload(row) for row in rows}
    for item in messages:
        item.feedback = mapping.get(str(getattr(item, "id", "")))


def rating_from_score(score: int) -> str:
    """1-2 星差评、3 星中评、4-5 星好评。

    `rating` 是派生值：episode 回填与质量统计沿用既有口径，不需要改。
    """
    value = int(score)
    if value <= 2:
        return FEEDBACK_NEGATIVE
    if value == 3:
        return FEEDBACK_NEUTRAL
    return FEEDBACK_POSITIVE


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
        rating: str = "",
        score: int | None = None,
        reason: str = "",
        comment: str = "",
    ) -> dict:
        """记录评价并回填 task_episode；同一用户改评覆盖同一行。

        优先使用 `score`（1-5 星，任务完成后的评价卡片）；`rating` 保留兼容
        旧的赞/踩入口。3 星是中评：只记录，不改变任务终态。
        """
        if score is not None:
            try:
                score = int(score)
            except (TypeError, ValueError):
                raise ValueError("score 必须为 1-5 的整数")
            if score < 1 or score > 5:
                raise ValueError("score 必须为 1-5 的整数")
            normalized_rating = rating_from_score(score)
        else:
            normalized_rating = str(rating or "").strip().lower()
            if normalized_rating not in (FEEDBACK_POSITIVE, FEEDBACK_NEGATIVE):
                raise ValueError("rating 必须为 positive 或 negative")
        normalized_reason = str(reason or "").strip().lower()
        if normalized_reason and normalized_reason not in FEEDBACK_REASONS:
            raise ValueError("reason 不在允许的枚举内")
        if normalized_rating == FEEDBACK_POSITIVE:
            # 好评不带原因，避免把「赞」也卷进归因维度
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
            "score": score,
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
            score=score,
        )
        return {
            "message_id": str(message_id),
            "rating": normalized_rating,
            "score": score,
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
        return feedback_payload(feedback)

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

    def _apply_to_episode(
        self, *, message_id: UUID, rating: str, reason: str, score: int | None = None
    ) -> None:
        from .task_episode_service import (
            ATTRIBUTION_RESULT_UNACCEPTABLE,
            OUTCOME_RESOLVED,
            OUTCOME_UNRESOLVED,
            TaskEpisodeService,
        )

        reaction = {
            "feedback": rating,
            "score": score,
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
        elif rating == FEEDBACK_POSITIVE:
            # 用户确认解决：只有 pending/resolved/unresolved 会被提升为 resolved
            service.mark_user_reaction(
                message_id=message_id,
                reaction=reaction,
                outcome=OUTCOME_RESOLVED,
                attribution="",
            )
        else:
            # 3 星中评：只记录评价，不改变任务终态（3 星不代表失败）
            service.mark_user_reaction(message_id=message_id, reaction=reaction)
