"""主动事件异步研判任务。

规则 Gate 无法确定时，``ProactiveEventService`` 先落一条 shadow 动态并派发本任务；
研判完成后把它升级为 feed 或保持 shadow（observe 模式只记录 would_accept）。
"""
import logging
from uuid import UUID

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.proactive_assessment_tasks.assess_proactive_feed",
    bind=True,
    max_retries=1,
    default_retry_delay=30,
)
def assess_proactive_feed(self, feed_id: str) -> dict:
    _scope_token = None
    try:
        from internal.extension.database_extension import db
        from internal.model import ProactiveFeedItem
        from internal.service.model_failover_context import (
            TRIGGER_USER_DELEGATED,
            reset_model_failover_context,
            set_model_failover_context,
        )
        from internal.service.proactive_assessment_service import (
            ProactiveAssessmentService,
        )
        from internal.service.proactive_decision_service import ProactiveDecisionService
        from internal.service.proactive_delivery_service import ProactiveDeliveryService
        from internal.service.proactive_feed_service import ProactiveFeedService

        item = db.session.query(ProactiveFeedItem).get(UUID(str(feed_id)))
        if item is None:
            return {"skipped": "not_found"}
        # 小钰主动研判是用户委托的主动式工作：归用户承担并绑定到本次动态。
        _scope_token = set_model_failover_context(
            account_id=item.owner_account_id,
            conversation_id=None,
            invoke_from="proactive",
            entrypoint="proactive_assessment",
            trigger_kind=TRIGGER_USER_DELEGATED,
            activity_kind="proactive_feed",
            activity_id=str(item.id),
        )
        payload = dict(item.payload or {})
        if str(payload.get("assessment_status") or "") != "pending":
            return {"skipped": "not_pending"}

        level = ProactiveDecisionService(db=db).get_level(item.owner_account_id)
        verdict = ProactiveAssessmentService(db=db).assess(item, level=level)
        feed = ProactiveFeedService(db=db)
        assessment = {
            "action": verdict.action,
            "confidence": verdict.confidence,
            "reason_code": verdict.reason_code,
            "user_value": verdict.user_value,
            "error": verdict.error,
        }
        should_deliver = verdict.action == "accept" and level != "results_only"
        if should_deliver:
            payload.update(
                {
                    "assessment_status": "done",
                    "assessment": assessment,
                    "would_accept": True,
                    "decision": "feed",
                    "delivery_level": 1,
                }
            )
            requires_action, attention_rank = feed._resolve_attention("unread", payload, 1)
            feed.update(
                item,
                payload=payload,
                status="unread",
                requires_action=requires_action,
                attention_rank=attention_rank,
            )
            ProactiveDeliveryService(session=db.session).deliver(item, level=1)
            return {"action": "feed", "feed_id": feed_id, "verdict": verdict.action}

        payload.update(
            {
                "assessment_status": "error" if verdict.action == "unavailable" else "done",
                "assessment": assessment,
                "would_accept": verdict.action == "accept",
                "decision": "silent",
                "delivery_level": 0,
            }
        )
        feed.update(
            item,
            payload=payload,
            status="shadow",
            requires_action=False,
            attention_rank=0,
        )
        return {"action": "silent", "feed_id": feed_id, "verdict": verdict.action}
    except Exception:
        logger.exception("主动研判任务失败 feed_id=%s", feed_id)
        raise
    finally:
        if _scope_token is not None:
            try:
                from internal.service.model_failover_context import (
                    reset_model_failover_context,
                )

                reset_model_failover_context(_scope_token)
            except Exception:
                logger.debug("重置主动研判计费上下文失败", exc_info=True)
