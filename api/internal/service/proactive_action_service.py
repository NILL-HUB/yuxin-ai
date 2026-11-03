"""主动式预执行（prepare-then-confirm）。

主动性从「提醒」走到「代劳」的最小闭环：
    - 小钰把动作准备好（创建一条待确认记录，落到审批中心「待处理」）；
    - 用户点确认后才真正执行；
    - 当前首个动作：重新启用「连续失败被自动停用」的定时任务。

约束：
    - 只做可回滚、低风险动作；高风险/资金/对外发送仍走原有工具审批；
    - 执行器轻量同步（启用任务），长任务执行不在确认请求里做；
    - 同一任务同时只保留一条 pending 方案，避免重复打扰。
"""

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Optional

from injector import inject

from internal.entity.schedule_task_entity import ScheduleTaskStatus
from internal.model.schedule_task import ScheduleTask
from internal.model.tool_confirmation import ToolConfirmation
from internal.service.base_service import BaseService
from internal.service.effect_service import KIND_LAUNCH, EffectService
from internal.service.tool_confirmation_service import ToolConfirmationService
from pkg.sqlalchemy import SQLAlchemy

PROACTIVE_ACTION_TOOL = "proactive_action"
ACTION_SCHEDULE_REENABLE = "schedule_reenable"
ACTION_SCHEDULE_RETRY = "schedule_retry"


@inject
@dataclass
class ProactiveActionService(BaseService):
    db: SQLAlchemy

    def prepare_schedule_reenable(
        self, account_id, task_id, feed_id: str = ""
    ) -> Optional[ToolConfirmation]:
        """若任务已被停用，准备一条「重新启用」待确认记录。"""
        if not account_id or not task_id:
            return None
        task = (
            self.db.session.query(ScheduleTask)
            .filter(
                ScheduleTask.id == task_id,
                ScheduleTask.account_id == account_id,
            )
            .first()
        )
        if task is None or task.enabled:
            return None

        existing = (
            self.db.session.query(ToolConfirmation)
            .filter(
                ToolConfirmation.owner_account_id == account_id,
                ToolConfirmation.tool_name == PROACTIVE_ACTION_TOOL,
                ToolConfirmation.status == "pending",
                ToolConfirmation.tool_input["task_id"].astext == str(task_id),
            )
            .first()
        )
        if existing is not None:
            return existing

        return ToolConfirmationService(db=self.db).create_confirmation(
            account=SimpleNamespace(id=account_id),
            tool_name=PROACTIVE_ACTION_TOOL,
            risk_level="medium",
            tool_input={
                "action_type": ACTION_SCHEDULE_REENABLE,
                "task_id": str(task_id),
                "task_name": task.name,
                "feed_id": feed_id,
            },
            reason=f"定时任务「{task.name}」连续失败已自动停用，建议重新启用",
            target_system="schedule",
            target_environment="user",
            impact_scope="重新启用该定时任务（可再次停用）",
            rollback_strategy="在定时任务页关闭该任务即可",
            expires_in_days=1,
            notify=True,
            source="proactive",
        )

    def prepare_schedule_retry(
        self, account_id, task_id, feed_id: str = ""
    ) -> Optional[ToolConfirmation]:
        """准备「重新启用并立即运行一次」方案（连续失败场景的默认动作）。"""
        confirmation = self.prepare_schedule_reenable(account_id, task_id, feed_id)
        if confirmation is None:
            return None
        self.update(
            confirmation,
            tool_input={
                **(confirmation.tool_input or {}),
                "action_type": ACTION_SCHEDULE_RETRY,
            },
            reason="定时任务连续失败已自动停用，建议重新启用并立即运行一次",
        )
        return confirmation

    def execute(self, confirmation: ToolConfirmation) -> None:
        """确认后执行（轻量同步动作）。"""
        payload = confirmation.tool_input or {}
        action_type = payload.get("action_type")
        if action_type not in (ACTION_SCHEDULE_REENABLE, ACTION_SCHEDULE_RETRY):
            return
        task = (
            self.db.session.query(ScheduleTask)
            .filter(
                ScheduleTask.id == payload.get("task_id"),
                ScheduleTask.account_id == confirmation.owner_account_id,
            )
            .first()
        )
        if task is None:
            self.update(confirmation, execution_summary="任务不存在，未执行")
            return
        # 撤销快照必须在改动前取：只记录受影响的那几个字段
        before_snapshot = {
            "enabled": bool(getattr(task, "enabled", False)),
            "status": str(getattr(task, "status", "") or ""),
        }
        self.update(
            task,
            enabled=True,
            status=ScheduleTaskStatus.ACTIVE.value,
        )
        if action_type == ACTION_SCHEDULE_RETRY:
            try:
                EffectService(db=self.db).enqueue(
                    KIND_LAUNCH,
                    f"schedule-retry:{confirmation.id}",
                    {"schedule_task_id": str(task.id)},
                    order_key=f"confirmation:{confirmation.id}",
                )
                summary = f"已重新启用定时任务「{task.name}」并派发一次立即执行"
            except Exception:
                import logging

                logging.getLogger(__name__).warning(
                    "派发任务执行失败（任务已启用）", exc_info=True
                )
                summary = f"已重新启用定时任务「{task.name}」（立即执行派发失败）"
        else:
            summary = f"已重新启用定时任务「{task.name}」"
        self.update(confirmation, execution_summary=summary)
        # 单槽撤销：这一步可回滚（恢复启用前的 enabled/status），下一步操作会覆盖它
        try:
            import logging

            from internal.service.agent_undo_service import AgentUndoService

            AgentUndoService(db=self.db).register(
                confirmation.owner_account_id,
                action_type=action_type,
                conversation_id=getattr(confirmation, "conversation_id", None),
                target_type="schedule_task",
                target_id=str(task.id),
                summary=summary,
                before_snapshot=before_snapshot,
                compensation={"kind": "restore_schedule_state"},
            )
        except Exception:
            logging.getLogger(__name__).warning("撤销槽位登记失败（不影响已执行动作）", exc_info=True)
