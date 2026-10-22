"""主动式内部事件源（P1）。

把「值得主动告诉用户」的内部信号统一收口，全部走同一个决策内核：
    - quota_low       积分/算力余额低于阈值
    - device_offline  调用设备失败（设备离线）
    - goal_stalled    长期目标长时间无进展（依赖 user_goal）

约束：
    - 事件必须带 reason（为什么现在找用户）；
    - silent 决策写 status=shadow，供影子统计，不进入用户列表；
    - 同类事件按 source_id 做日级幂等（一天最多提醒一次）。
"""

from dataclasses import dataclass
from datetime import date
from typing import Optional

from injector import inject

from internal.model.billing import CreditAccount
from internal.service.base_service import BaseService
from internal.service.proactive_decision_service import (
    ACTION_SILENT,
    ProactiveCandidate,
    ProactiveDecisionService,
)
from internal.service.proactive_feed_service import (
    DELIVERY_LEVELS,
    ProactiveFeedService,
)
from internal.service.user_goal_service import UserGoalService
from pkg.sqlalchemy import SQLAlchemy

DEFAULT_QUOTA_THRESHOLD = 100


@inject
@dataclass
class ProactiveEventService(BaseService):
    db: SQLAlchemy

    def check_quota_low(
        self, account_id, threshold: int = DEFAULT_QUOTA_THRESHOLD
    ) -> Optional[dict]:
        """积分余额低于阈值时发一次提醒（日级幂等）。"""
        account = (
            self.db.session.query(CreditAccount)
            .filter(CreditAccount.account_id == account_id)
            .first()
        )
        if account is None:
            return None
        available = int(account.available_tokens or 0)
        if available > threshold:
            return None

        return self._publish(
            account_id,
            ProactiveCandidate(
                kind="quota_low",
                is_result=True,
                requires_action=True,
                confidence=1.0,
                risk="medium",
                priority="high",
            ),
            title="积分/算力即将用尽",
            summary=f"当前可用 {available}，低于提醒阈值 {threshold}。",
            reason="余额不足会导致后续任务无法执行",
            source_type="quota",
            source_id=f"quota-low:{date.today().isoformat()}",
            payload={"available": available, "threshold": threshold},
        )

    def report_device_offline(
        self, account_id, device_name: str = "", device_id: str = ""
    ) -> Optional[dict]:
        """设备不可达时提醒（日级幂等）。"""
        return self._publish(
            account_id,
            ProactiveCandidate(
                kind="device_offline",
                is_result=True,
                requires_action=True,
                confidence=1.0,
                risk="medium",
                priority="high",
            ),
            title="设备当前不在线",
            summary=f"{device_name or '你的设备'} 未连接，本机任务暂时无法执行。",
            reason="你配置了需要本机执行的任务，但设备当前离线",
            source_type="device",
            source_id=f"device-offline:{device_id or 'default'}:{date.today().isoformat()}",
            payload={"device_id": device_id, "device_name": device_name},
        )

    def check_stalled_goals(self, account_id, days: int = 7) -> list[dict]:
        """长期目标超过 N 天无进展时提醒（每个目标每天最多一次）。"""
        goals = UserGoalService(db=self.db).find_stalled(account_id, days=days)
        results: list[dict] = []
        for goal in goals:
            last = goal.last_progress_at or goal.created_at
            result = self._publish(
                account_id,
                ProactiveCandidate(
                    kind="goal_stalled",
                    is_result=True,
                    requires_action=True,
                    confidence=1.0,
                    risk="low",
                    priority="normal",
                ),
                title=f"目标「{goal.title}」已经 {days} 天没有进展",
                summary=f"上次推进：{last.strftime('%Y-%m-%d') if last else '未知'}",
                reason=f"这是你设的长期目标「{goal.title}」，超过 {days} 天没有更新进展",
                source_type="goal",
                source_id=f"goal-stalled:{goal.id}:{date.today().isoformat()}",
                payload={"goal_id": str(goal.id), "goal_title": goal.title},
            )
            if result:
                results.append(result)
        return results

    def _publish(
        self,
        account_id,
        candidate: ProactiveCandidate,
        *,
        title: str,
        summary: str,
        reason: str,
        source_type: str,
        source_id: str,
        payload: Optional[dict] = None,
    ) -> Optional[dict]:
        decision = ProactiveDecisionService(db=self.db).decide(account_id, candidate)
        item = ProactiveFeedService(db=self.db).publish(
            account_id=account_id,
            kind=candidate.kind,
            title=title,
            summary=summary,
            reason=reason,
            source_type=source_type,
            source_id=source_id,
            priority=candidate.priority,
            status="shadow" if decision.action == ACTION_SILENT else "unread",
            payload={
                **(payload or {}),
                "decision": decision.action,
                "delivery_level": DELIVERY_LEVELS.get(decision.action, 1),
            },
        )
        if item is None:
            return None
        return {"id": str(item.id), "decision": decision.action}
