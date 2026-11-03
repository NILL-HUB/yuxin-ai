"""Effect 默认 handler 注册（进程内注册表，不做动态插件加载）。

每个 handler 都必须有真实调用方：
- deliver：ToolConfirmationService.create_confirmation -> EffectService.enqueue
- launch：ProactiveActionService.execute -> EffectService.enqueue
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_registered = False


def ensure_default_handlers() -> None:
    global _registered
    if _registered:
        return
    from internal.service.effect_service import (
        KIND_DELIVER,
        KIND_LAUNCH,
        EffectResult,
        EffectService,
    )

    def _handle_deliver(payload: dict):
        confirmation_id = str(payload.get("confirmation_id") or "").strip()
        if not confirmation_id:
            return EffectResult("dropped", "缺少 confirmation_id")
        from internal.model import ToolConfirmation
        from internal.service.tool_confirmation_service import notify_confirmation_required

        try:
            from internal.extension.database_extension import db

            confirmation = (
                db.session.query(ToolConfirmation)
                .filter(ToolConfirmation.id == confirmation_id)
                .first()
            )
            if confirmation is None:
                return EffectResult("dropped", "审批记录不存在")
            notify_confirmation_required(confirmation)
            return EffectResult("succeeded")
        except Exception as exc:
            logger.warning("审批提醒投递失败 confirmation=%s", confirmation_id, exc_info=True)
            return EffectResult("pending", str(exc or "投递失败"))

    def _handle_launch(payload: dict):
        schedule_task_id = str(payload.get("schedule_task_id") or "").strip()
        if not schedule_task_id:
            return EffectResult("dropped", "缺少 schedule_task_id")
        try:
            from internal.task.schedule_tasks import schedule_task_execute

            schedule_task_execute.delay(schedule_task_id)
            return EffectResult("succeeded")
        except Exception as exc:
            logger.warning("定时任务派发失败 schedule_task_id=%s", schedule_task_id, exc_info=True)
            return EffectResult("pending", str(exc or "派发失败"))

    EffectService.register_handler(KIND_DELIVER, _handle_deliver)
    EffectService.register_handler(KIND_LAUNCH, _handle_launch)
    _registered = True
