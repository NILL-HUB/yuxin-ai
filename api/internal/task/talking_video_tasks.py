"""口播视频任务（TTS + 百炼口型驱动 + ffmpeg 合成 + 成品库；完成后回填对话）。

为什么走 Celery：一段 60 秒口播要分 10+ 段生成（每段分钟级），总耗时可能十几分钟；
工具层必须「提交即返回」，完成后经 artifact 通知在对话中展示成片（与百炼文生视频同一模式）。
"""
from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    name="internal.task.talking_video_tasks.talking_video_generate_task",
    soft_time_limit=3600,
    time_limit=3900,
    max_retries=0,
    # 用户可见产物 + 预扣计费的任务：worker 重启/崩溃时默认 acks_late=False 会
    # 在执行前 ack → 消息静默丢失 → 预扣不退、用户永远等不到视频。
    # 重复投递由任务开头的 already_settled 幂等检查兜住（已结算直接跳过）。
    acks_late=True,
    reject_on_worker_lost=True,
)
def talking_video_generate_task(self, account_id: str, params: dict):
    """生成口播视频（异步）；成功回填对话、失败回告可读原因。"""
    from uuid import UUID

    from app.http.module import injector
    from internal.service.account_service import AccountService
    from internal.service.talking_video_billing_service import already_settled
    from internal.service.talking_video_service import TalkingVideoService
    from internal.task.video_edit_tasks import _notify_artifact, notify_video_edit_failed

    payload = dict(params or {})
    message_id = str(payload.pop("message_id", "") or "")
    conversation_id = str(payload.pop("conversation_id", "") or "")
    billing_task_id = str(payload.pop("billing_task_id", "") or "")
    billing_resource_id = str(payload.pop("billing_resource_id", "") or "")
    precharged_credits = int(payload.pop("precharged_credits", 0) or 0)
    name = str(payload.get("name") or "口播视频")

    # 幂等：acks_late 重投时若该任务已结算，直接跳过，避免重复调用供应商。
    try:
        if already_settled(billing_task_id):
            logger.info("口播视频任务已结算，跳过重复执行 task_id=%s", billing_task_id)
            return {"ok": True, "skipped": "already_settled"}
    except Exception:  # noqa: BLE001 - 幂等检查失败不阻止正常执行
        logger.warning("口播视频幂等检查失败，按未结算继续 task_id=%s", billing_task_id, exc_info=True)

    try:
        account = injector.get(AccountService).get_account(UUID(str(account_id)))
        result = injector.get(TalkingVideoService).generate(account=account, **payload)
    except Exception as exc:  # noqa: BLE001 - 任务层统一转可读失败通知
        logger.warning("口播视频生成失败 account_id=%s", account_id, exc_info=True)
        _settle(account_id, billing_task_id, billing_resource_id, precharged_credits, False, 0)
        notify_video_edit_failed(
            account_id=str(account_id),
            name=name,
            error_message=str(exc)[:300],
            tool="create_talking_video",
        )
        return {"ok": False, "error": str(exc)}

    _settle(
        account_id,
        billing_task_id,
        billing_resource_id,
        precharged_credits,
        True,
        result.duration_sec,
    )
    _notify_artifact(
        account_id=str(account_id),
        message_id=message_id,
        conversation_id=conversation_id,
        result={"artifact": result.artifact},
        tool="create_talking_video",
    )
    return {
        "ok": True,
        "document_id": result.document_id,
        "knowledge_base_id": result.knowledge_base_id,
        "name": result.name,
        "url": result.url,
        "duration_sec": result.duration_sec,
        "segments": result.segments,
    }


def _settle(account_id, task_id, resource_id, precharged_credits, ok, duration_sec):
    """按真实时长结算（幂等；失败只告警，不阻断成片回填）。"""
    if not task_id:
        return
    try:
        from internal.service.talking_video_billing_service import settle

        settle(
            account_id,
            task_id=task_id,
            ok=ok,
            duration_sec=duration_sec,
            resource_id=resource_id,
            precharged_credits=precharged_credits,
        )
    except Exception:
        logger.warning("口播视频计费结算失败 task_id=%s", task_id, exc_info=True)
