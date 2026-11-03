"""主动式内部事件源（P1）。

统一事件入口：所有「值得主动告诉用户」的信号都构造成 ``ProactiveEvent``，
经 ``ingest`` 做**廉价预筛 → 唤醒预算 → 决策 → 落动态流**。

事件源：
    - quota_low            积分/算力余额低于阈值
    - device_offline       调用设备失败（设备离线）
    - goal_stalled         长期目标长时间无进展
    - membership_expiring  会员/套餐即将到期
    - storage_quota        存储空间即将用尽

约束：
    - 事件必须带 reason（为什么现在找用户）；
    - 预筛失败/预算耗尽时写 status=shadow，供影子统计，不进入用户列表；
    - 同类事件按 source_id 做日级幂等（一天最多提醒一次）。
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Optional
from zoneinfo import ZoneInfo

from injector import inject
from redis import Redis

from internal.model.billing import CreditAccount, Membership
from internal.core.proactive.source import ProactiveSource, ProactiveSourceRegistry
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
# 存储预警两级：80% 软提醒、90% 高优先级；默认按软阈值进入判断。
DEFAULT_STORAGE_PERCENT_THRESHOLD = 80
DEFAULT_STORAGE_HIGH_PERCENT = 90
DEFAULT_MEMBERSHIP_EXPIRY_DAYS = 7
# 每日唤醒预算：超过后只写影子，不再产生决策/打扰（防事件源扩张后成本失控）。
DEFAULT_DAILY_WAKE_LIMIT = 10
_MIN_CONFIDENCE = 0.3


@dataclass(frozen=True)
class ProactiveEvent:
    """一个候选主动事件。"""

    kind: str
    account_id: Any
    title: str
    summary: str
    reason: str
    source_type: str
    source_id: str
    priority: str = "normal"
    is_result: bool = False
    requires_action: bool = False
    confidence: float = 1.0
    risk: str = "safe"
    payload: dict = field(default_factory=dict)


@inject
@dataclass
class ProactiveEventService(BaseService):
    db: SQLAlchemy
    redis_client: Redis

    def __post_init__(self) -> None:
        registry = ProactiveSourceRegistry()
        for source in (
            ProactiveSource(
                kind="quota",
                description="积分/算力余额低于阈值",
                handler=self.check_quota_low,
                pull=True,
                default_priority="high",
            ),
            ProactiveSource(
                kind="device_offline",
                description="需要本机执行的任务遇到设备离线",
                handler=self.report_device_offline,
                default_priority="high",
            ),
            ProactiveSource(
                kind="goal_stalled",
                description="长期目标超过 N 天没有进展",
                handler=self.check_stalled_goals,
                pull=True,
            ),
            ProactiveSource(
                kind="membership_expiry",
                description="会员/套餐即将到期",
                handler=self.check_membership_expiring,
                pull=True,
            ),
            ProactiveSource(
                kind="storage_quota",
                description="存储空间达到 80%/90% 阈值",
                handler=self.check_storage_quota,
                pull=True,
            ),
            ProactiveSource(
                kind="recycle_purged",
                description="回收站达到容量上限后自动清理",
                handler=self.report_recycle_auto_purged,
            ),
            ProactiveSource(
                kind="document_index_failed",
                description="知识库素材解析失败，检索不到",
                handler=self.report_document_index_failed,
            ),
        ):
            registry.register(source)
        self._source_registry = registry

    def run_source(self, kind: str, **kwargs):
        """按注册表调用事件源；新增源不再直接 import 具体方法。"""
        return self._source_registry.get(kind).handler(**kwargs)

    def source_kinds(self) -> list[str]:
        return self._source_registry.kinds()

    # ------------------------------------------------------------------
    # 统一入口
    # ------------------------------------------------------------------

    def ingest(self, event: ProactiveEvent) -> Optional[dict]:
        """预筛 → 唤醒预算 → 决策 → 发布；返回 ``{id, action}``。"""
        if not event.account_id or not event.reason:
            return None

        prefilter = self._prefilter_reason(event)
        if prefilter is not None:
            return self._emit(event, action=ACTION_SILENT, reason=prefilter)

        decision = ProactiveDecisionService(db=self.db).decide(
            event.account_id,
            ProactiveCandidate(
                kind=event.kind,
                is_result=event.is_result,
                requires_action=event.requires_action,
                confidence=event.confidence,
                risk=event.risk,
                priority=event.priority,
            ),
        )
        if getattr(decision, "needs_assessment", False):
            return self._emit_assessment(event, decision)
        return self._emit(event, action=decision.action, reason=decision.reason)

    def _emit_assessment(self, event: ProactiveEvent, decision) -> Optional[dict]:
        """规则无法确定时先落影子，再异步研判；研判完成前不打扰用户。"""
        item = ProactiveFeedService(db=self.db).publish(
            account_id=event.account_id,
            kind=event.kind,
            title=event.title,
            summary=event.summary,
            reason=decision.reason or event.reason,
            source_type=event.source_type,
            source_id=event.source_id,
            priority=event.priority,
            status="shadow",
            delivery_level=0,
            payload={
                **(event.payload or {}),
                "decision": decision.provisional_action or ACTION_SILENT,
                "delivery_level": 0,
                "is_result": event.is_result,
                "requires_action": event.requires_action,
                "confidence": event.confidence,
                "assessment_status": "pending",
                "provisional_action": decision.provisional_action or ACTION_SILENT,
            },
        )
        if item is None:
            return None
        try:
            from internal.task.proactive_assessment_tasks import assess_proactive_feed

            assess_proactive_feed.delay(str(item.id))
        except Exception:
            logger.warning("派发主动研判任务失败 feed=%s", item.id, exc_info=True)
        return {"id": str(item.id), "action": "assessing"}

    def _prefilter_reason(self, event: ProactiveEvent) -> Optional[str]:
        """廉价的「是否值得唤醒」判断；返回原因表示直接静默。"""
        if not str(event.summary or "").strip():
            return "事件缺少摘要，不唤醒"
        # 结果与待决策动作优先于置信度/预算：它们不是「机会」，而是用户预期内的
        # 交付或必须由人处理的后果，不能被预筛静默。
        if not event.is_result and not event.requires_action:
            if event.confidence < _MIN_CONFIDENCE:
                return "置信度不足，不唤醒"
            if not self._consume_wake_budget(event.account_id):
                return "今日唤醒预算已用尽，转影子记录"
        return None

    def _consume_wake_budget(self, account_id) -> bool:
        """每日唤醒预算（Redis 计数）；按用户时区自然日重置，Redis 不可用时不阻塞。"""
        local_date = date.today()
        try:
            tz = ZoneInfo(ProactiveDecisionService(db=self.db).get_timezone(account_id))
            local_date = datetime.now(tz).date()
        except Exception:
            pass
        key = f"proactive:wake:{account_id}:{local_date.isoformat()}"
        try:
            count = int(self.redis_client.incr(key))
            if count == 1:
                self.redis_client.expire(key, 2 * 86400)
            return count <= DEFAULT_DAILY_WAKE_LIMIT
        except Exception:
            return True

    def _emit(
        self, event: ProactiveEvent, *, action: str, reason: str
    ) -> Optional[dict]:
        item = ProactiveFeedService(db=self.db).publish(
            account_id=event.account_id,
            kind=event.kind,
            title=event.title,
            summary=event.summary,
            reason=reason or event.reason,
            source_type=event.source_type,
            source_id=event.source_id,
            priority=event.priority,
            status="shadow" if action == ACTION_SILENT else "unread",
            payload={
                **(event.payload or {}),
                "decision": action,
                "delivery_level": DELIVERY_LEVELS.get(action, 1),
                # 预算与注意力排序的稳定字段：结果/待决策项不占主动机会预算。
                "is_result": event.is_result,
                "requires_action": event.requires_action,
            },
        )
        if item is None:
            return None
        return {"id": str(item.id), "action": action}

    # ------------------------------------------------------------------
    # 事件源
    # ------------------------------------------------------------------

    def check_quota_low(
        self, account_id, threshold: int = DEFAULT_QUOTA_THRESHOLD
    ) -> Optional[dict]:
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
        return self.ingest(
            ProactiveEvent(
                kind="quota_low",
                account_id=account_id,
                title="积分/算力即将用尽",
                summary=f"当前可用 {available}，低于提醒阈值 {threshold}。",
                reason="余额不足会导致后续任务无法执行",
                source_type="quota",
                source_id=f"quota-low:{date.today().isoformat()}",
                priority="high",
                is_result=True,
                requires_action=True,
                risk="medium",
                payload={"available": available, "threshold": threshold},
            )
        )

    def report_device_offline(
        self, account_id, device_name: str = "", device_id: str = ""
    ) -> Optional[dict]:
        return self.ingest(
            ProactiveEvent(
                kind="device_offline",
                account_id=account_id,
                title="设备当前不在线",
                summary=f"{device_name or '你的设备'} 未连接，本机任务暂时无法执行。",
                reason="你配置了需要本机执行的任务，但设备当前离线",
                source_type="device",
                source_id=f"device-offline:{device_id or 'default'}:{date.today().isoformat()}",
                priority="high",
                is_result=True,
                requires_action=True,
                risk="medium",
                payload={"device_id": device_id, "device_name": device_name},
            )
        )

    def check_stalled_goals(self, account_id, days: int = 7) -> list[dict]:
        goals = UserGoalService(db=self.db).find_stalled(account_id, days=days)
        results: list[dict] = []
        for goal in goals:
            last = goal.last_progress_at or goal.created_at
            result = self.ingest(
                ProactiveEvent(
                    kind="goal_stalled",
                    account_id=account_id,
                    title=f"目标「{goal.title}」已经 {days} 天没有进展",
                    summary=f"上次推进：{last.strftime('%Y-%m-%d') if last else '未知'}",
                    reason=f"这是你设的长期目标「{goal.title}」，超过 {days} 天没有更新进展",
                    source_type="goal",
                    source_id=f"goal-stalled:{goal.id}:{date.today().isoformat()}",
                    is_result=True,
                    requires_action=True,
                    risk="low",
                    payload={"goal_id": str(goal.id), "goal_title": goal.title},
                )
            )
            if result:
                results.append(result)
        return results

    def check_membership_expiring(
        self, account_id, days: int = DEFAULT_MEMBERSHIP_EXPIRY_DAYS
    ) -> Optional[dict]:
        now = datetime.now(UTC).replace(tzinfo=None)
        row = (
            self.db.session.query(Membership)
            .filter(
                Membership.account_id == account_id,
                Membership.status == "active",
                Membership.expires_at >= now,
                Membership.expires_at <= now + timedelta(days=max(int(days), 1)),
            )
            .order_by(Membership.expires_at)
            .first()
        )
        if row is None:
            return None
        return self.ingest(
            ProactiveEvent(
                kind="membership_expiring",
                account_id=account_id,
                title=f"会员将在 {days} 天内到期",
                summary=f"到期时间：{row.expires_at.strftime('%Y-%m-%d')}",
                reason="会员到期后相关权益与额度会失效",
                source_type="membership",
                source_id=f"membership-expiring:{row.id}:{date.today().isoformat()}",
                is_result=True,
                requires_action=True,
                risk="low",
                payload={"membership_id": str(row.id)},
            )
        )

    def check_storage_quota(
        self, account_id, threshold: int = DEFAULT_STORAGE_PERCENT_THRESHOLD
    ) -> Optional[dict]:
        from internal.service.storage_quota_service import StorageQuotaService

        try:
            usage = StorageQuotaService(db=self.db).get_usage_summary(account_id)
        except Exception:
            return None
        percent = float(usage.get("usage_percent") or 0.0)
        if percent < threshold:
            return None
        cloud = usage.get("cloud") or {}
        recycle_bytes = int(cloud.get("recycle_bytes") or 0)
        used_gb = round(float(usage.get("used_bytes") or 0) / (1024**3), 1)
        total_gb = round(float(usage.get("total_bytes") or 0) / (1024**3), 1)
        recycle_gb = round(recycle_bytes / (1024**3), 1)
        level = "high" if percent >= DEFAULT_STORAGE_HIGH_PERCENT else "soft"
        if level == "high":
            title = "存储空间即将用尽"
            priority = "high"
            risk = "medium"
        else:
            title = f"存储空间已用 {percent:.0f}%"
            priority = "normal"
            risk = "low"
        summary = f"已用 {percent}%（{used_gb}GB / {total_gb}GB）"
        if recycle_bytes > 0:
            summary += f"，其中回收站占 {recycle_gb}GB，可到回收站彻底删除释放"
        return self.ingest(
            ProactiveEvent(
                kind="storage_quota",
                account_id=account_id,
                title=title,
                summary=summary,
                reason="空间不足会导致上传失败、成品无法入库；回收站内容可在彻底删除后立即释放",
                source_type="storage",
                # 80% 与 90% 分开幂等，跨天各提醒一次
                source_id=f"storage-quota-{level}:{date.today().isoformat()}",
                priority=priority,
                is_result=True,
                requires_action=True,
                risk=risk,
                payload={
                    "usage_percent": percent,
                    "used_bytes": usage.get("used_bytes"),
                    "total_bytes": usage.get("total_bytes"),
                    "recycle_bytes": recycle_bytes,
                    "level": level,
                },
            )
        )

    def report_recycle_auto_purged(
        self,
        account_id,
        *,
        purged_count: int,
        freed_bytes: int,
        cap_bytes: int,
    ) -> Optional[dict]:
        """回收站每小时巡检自动清理后告知用户（同账号每天最多一条）。"""
        if purged_count <= 0:
            return None
        freed_gb = round(freed_bytes / (1024**3), 2)
        cap_gb = round(cap_bytes / (1024**3), 2)
        return self.ingest(
            ProactiveEvent(
                kind="storage_recycle_auto_purge",
                account_id=account_id,
                title="回收站已自动清理旧内容",
                summary=(
                    f"为保持在容量上限内，已彻底删除 {purged_count} 项最旧的回收站内容"
                    f"（释放约 {freed_gb}GB；当前上限 {cap_gb}GB）。"
                ),
                reason="回收站占用达到账号上限；更早的内容已超出保留能力",
                source_type="storage",
                source_id=f"recycle-auto-purge:{date.today().isoformat()}",
                priority="high",
                is_result=True,
                requires_action=False,
                risk="medium",
                payload={
                    "purged_count": purged_count,
                    "freed_bytes": freed_bytes,
                    "cap_bytes": cap_bytes,
                },
            )
        )

    def report_document_index_failed(
        self,
        account_id,
        document_id,
        document_name: str = "",
        knowledge_base_id=None,
        error: str = "",
    ) -> Optional[dict]:
        """素材解析失败：用户以为已入库，实际检索不到。

        同文档只提醒一次（source_id 固定），避免用户重试解析时反复打扰；
        错误摘要截断到 80 字，详情留在 payload 里供动态详情展示。
        """
        if not account_id or not document_id:
            return None
        name = str(document_name or "素材").strip() or "素材"
        reason_text = str(error or "").strip().replace("\n", " ")
        summary = f"「{name}」未能完成解析"
        if reason_text:
            summary += f"：{reason_text[:80]}"
        return self.ingest(
            ProactiveEvent(
                kind="document_failed",
                account_id=account_id,
                title="素材解析失败",
                summary=summary,
                reason="这份素材现在无法被检索到，等于没有入库",
                source_type="knowledge_document",
                source_id=f"document-index-failed:{document_id}",
                priority="normal",
                is_result=True,
                requires_action=False,
                risk="safe",
                payload={
                    "document_id": str(document_id),
                    "document_name": name,
                    "knowledge_base_id": str(knowledge_base_id or ""),
                    "error": str(error or "")[:500],
                },
            )
        )
