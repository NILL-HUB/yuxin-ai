"""用户模型预测 → 主动动态（成熟化接线，2026-12-19）。

## 从「只写影子」升级为受控投递

旧版本（2026-11-14）只把预测写进 ``status='shadow'``，理由是准确率未验证；
2026-12-19 起预测器补齐任务/日程/目标/最近对话/反馈信号并完成大样本回放，
按下面的门控接入既有 ``ProactiveEventService.ingest()`` 统一决策链：

1. **高置信预测（≥ ``DELIVERY_MIN_CONFIDENCE``）走 ingest**：
   - 受用户主动性档位约束（``results_only`` → 自动转 shadow；默认
     ``opportunities`` → 进动态流）；
   - 受每日唤醒/主动提醒预算、用户静默时段/反馈抑制（预测器侧已过滤）；
   - payload 保留 ``action_type / confidence / evidence / reason`` 证据链。
2. **低置信预测（0.6–0.7）仍写 shadow**：保留审计样本但不打扰用户。
3. **用户反馈闭环**：预测器读取 ``proactive_feed`` 的 ``not_useful`` /
   ``dismissed`` / ``mute_kind`` 自动抑制相应动作类型或全量静默。

## 幂等

同一账号 + 同一天 + 同一 action_type 使用稳定 ``source_id``，任务重试或同日
多次执行由 ``(owner, source_type, source_id)`` 唯一约束保证只落一条。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from celery import shared_task

logger = logging.getLogger(__name__)

TASK_NAME = "internal.task.proactive_user_model_tasks.generate_user_model_suggestions"

# 只有高置信预测才进入可见动态流；0.6–0.7 保留为影子审计样本。
DELIVERY_MIN_CONFIDENCE = 0.7


def _active_accounts(limit: int) -> list[str]:
    """近 7 天有消息的账号（避免全库扫）。"""
    from internal.extension.database_extension import db
    from sqlalchemy import text

    rows = db.session.execute(
        text(
            """SELECT DISTINCT c.created_by::text
               FROM message m JOIN conversation c ON c.id = m.conversation_id
               WHERE m.created_at >= now() - interval '7 days'
                 AND c.created_by IS NOT NULL
               LIMIT :n"""
        ),
        {"n": max(int(limit), 1)},
    ).fetchall()
    return [str(r[0]) for r in rows if r[0]]


def _source_id(account_id: str, today: str, action_type: str) -> str:
    return f"user_model:{account_id}:{today}:{action_type}"


def _publish_shadow(feed, *, account_id: str, pred, source_id: str, reason: str) -> bool:
    item = feed.publish(
        account_id=account_id,
        kind="user_model_suggestion",
        title=pred.label,
        summary=reason,
        reason=reason,
        payload={
            "action_type": pred.action_type,
            "confidence": pred.confidence,
            "evidence": list(pred.evidence),
            "reason": reason,
            "shadow_only": True,
        },
        source_type="user_model",
        source_id=source_id,
        priority="low",
        status="shadow",
        delivery_level=0,
        aggregate=False,
    )
    return item is not None


def _deliver_via_ingest(db, *, account_id: str, pred, source_id: str, reason: str) -> bool:
    """高置信预测走统一主动事件决策链（档位/预算/静默时段/反馈全由既有链路管）。"""
    from internal.extension.redis_extension import redis_client
    from internal.service.proactive_event_service import (
        ProactiveEvent,
        ProactiveEventService,
    )

    event = ProactiveEvent(
        kind="user_model_suggestion",
        account_id=account_id,
        title=pred.label,
        summary=reason,
        reason=reason,
        source_type="user_model",
        source_id=source_id,
        priority="low",
        is_result=False,
        requires_action=False,
        confidence=float(pred.confidence),
        risk="safe",
        payload={
            "action_type": pred.action_type,
            "confidence": pred.confidence,
            "evidence": list(pred.evidence),
            "reason": reason,
            "shadow_only": False,
        },
    )
    result = ProactiveEventService(db=db, redis_client=redis_client).ingest(event)
    return result is not None


def generate_suggestions_for_account(account_id: str, *, deliver: bool = True) -> int:
    """对单个账号跑预测并按门控投递/shadow；返回写入条数（失败返回 0，不抛）。"""
    try:
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.service.memory.user_model_predictor import UserModelPredictor
        from internal.service.proactive_feed_service import ProactiveFeedService
        from internal.extension.database_extension import db

        owner_key = MemoryOwnerKey.for_user(account_id).to_key()
        preds = UserModelPredictor().predict(owner_key, limit=3)
        if not preds:
            return 0

        today = datetime.now(UTC).strftime("%Y%m%d")
        feed = ProactiveFeedService(db=db)
        written = 0
        for p in preds:
            source_id = _source_id(str(account_id), today, p.action_type)
            reason = (
                str(p.reason or "").strip()
                or f"根据你的长期记忆与近期安排推断：{p.label}"
            )[:200]
            eligible = bool(deliver) and float(p.confidence) >= DELIVERY_MIN_CONFIDENCE
            if eligible:
                try:
                    if _deliver_via_ingest(
                        db, account_id=account_id, pred=p, source_id=source_id, reason=reason
                    ):
                        written += 1
                    continue
                except Exception:
                    logger.warning(
                        "用户模型预测 ingest 失败，降级写影子 account=%s action=%s",
                        str(account_id)[:12], p.action_type, exc_info=True,
                    )
            if _publish_shadow(
                feed, account_id=account_id, pred=p, source_id=source_id, reason=reason
            ):
                written += 1
        return written
    except Exception:
        logger.warning("用户模型预测写入失败 account=%s", str(account_id)[:12], exc_info=True)
        return 0


@shared_task(name=TASK_NAME, bind=True, max_retries=1, default_retry_delay=60)
def generate_user_model_suggestions(self, limit_accounts: int = 50) -> dict:
    """每日任务：对活跃账号生成受控的预测建议（高置信走主动事件决策链）。"""
    try:
        accounts = _active_accounts(limit_accounts)
        total = 0
        for acc_id in accounts:
            total += generate_suggestions_for_account(acc_id)
        logger.info(
            "用户模型预测完成：accounts=%d written=%d", len(accounts), total
        )
        return {"accounts": len(accounts), "written": total}
    except Exception as exc:
        logger.warning("用户模型预测任务失败", exc_info=True)
        raise self.retry(exc=exc)
