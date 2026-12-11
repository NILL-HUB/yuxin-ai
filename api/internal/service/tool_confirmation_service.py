from dataclasses import dataclass, field
import logging
import os
import threading
from datetime import UTC, datetime, timedelta

from injector import inject

from internal.core.agent.turn_context import strip_turn_context
from internal.exception import NotFoundException
from internal.extension.redis_extension import redis_client
from internal.model import Account, ToolConfirmation
from internal.security.tool_call_guard import build_non_interruptible_write_audit_hint
from internal.security.tool_input_redaction import redact_tool_input
from internal.service.action_consequence import resolve_consequence
from internal.service.effect_service import KIND_DELIVER, EffectService
from internal.service.mandate_service import MandateService
from internal.service.tool_invocation_audit_service import ToolInvocationAuditService
from internal.service.work_item_service import (
    KIND_TOOL_CONFIRMATION,
    STATE_CANCELLED,
    STATE_DONE,
    STATE_WAITING_PERSON,
    WorkItemService,
)
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService


logger = logging.getLogger(__name__)

# 兜底取消期限：到期仍未决的 pending 记录由定时任务置为 cancelled。
# 语义边界（用户明确要求）：**绝不"超时自动继续"**，只可能超时取消；
# Agent 的实际等待窗口远短于该期限（等不到就按安全默认处理），此期限用于清理残留记录。
CONFIRMATION_RETENTION_DAYS = 7
# 已决议（confirmed/cancelled）审批记录的**展示**留存窗口：超期即物理清理。
# 为什么需要：兜底扫描此前只取消「到期未决」的 pending，**已决议记录永不删除**——
# 审批中心会无限累积历史（实测残留 8 月的老记录，用户反馈「很杂乱」）。
# 决议留痕本身另有审计表（tool_invocation_audit），故此处清理不丢审计。
CONFIRMATION_HISTORY_RETENTION_DAYS = 30

# 审批事件名（WS / 推送共用；前端审批中心与确认卡据此刷新）
CONFIRMATION_REQUIRED_EVENT = "tool_confirmation_required"
CONFIRMATION_RESOLVED_EVENT = "tool_confirmation_resolved"


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def notify_confirmation_required(confirmation: "ToolConfirmation") -> None:
    """审批创建后的最佳努力通知：WS（App 内实时） + 系统推送（离线可达，带深链）。

    失败只记录、不上抛——确认的主链路是「DB 记录 + Agent 轮询状态」，
    通知只是让用户更快看到。深链以 confirmation_id 为准，不依赖会话上下文。
    """
    try:
        owner_id = getattr(confirmation, "owner_account_id", None)
        confirmation_id = str(getattr(confirmation, "id", "") or "")
        if not owner_id or not confirmation_id:
            return
        summary = str(
            getattr(confirmation, "execution_summary", "")
            or getattr(confirmation, "reason", "")
            or ""
        )
        payload = {
            "type": "tool_confirmation",
            "confirmation_id": confirmation_id,
            "tool_name": str(getattr(confirmation, "tool_name", "") or ""),
            "risk_level": str(getattr(confirmation, "risk_level", "") or ""),
            "summary": summary[:200],
            "conversation_id": str(getattr(confirmation, "conversation_id", "") or ""),
            "deep_link": f"/approvals?confirmation_id={confirmation_id}",
        }
        try:
            from internal.lib.websocket_manager import ws_manager

            ws_manager.emit_to_account(owner_id, CONFIRMATION_REQUIRED_EVENT, payload)
        except Exception:
            logger.debug("审批 WS 通知失败", exc_info=True)
        try:
            from app.http.module import injector
            from internal.service.push_service import PushGatewayService

            injector.get(PushGatewayService).notify_account(
                owner_id,
                title=f"需要你确认：{payload['tool_name'] or '高风险操作'}",
                body=payload["summary"] or "Agent 正在等待你的确认后继续执行。",
                # 手机锁屏点通知直达移动端审批页（带确认 id，落地后高亮对应卡片）
                click_url=f"/m/approvals?confirmation_id={confirmation_id}",
                data={
                    "type": "tool_confirmation",
                    "confirmation_id": confirmation_id,
                    "conversation_id": payload["conversation_id"],
                    "deep_link": payload["deep_link"],
                },
            )
        except Exception:
            logger.debug("审批系统推送失败", exc_info=True)
        # 短信通道（第三通道，腾讯云）：无 App 关键触达；受用户开关/手机号/频控/配置四重门控，
        # 内部 best-effort（失败只记录）；上行短码决议见 sms_callback_routes
        try:
            from app.http.module import injector
            from internal.service.sms_notify_service import SmsNotifyService

            injector.get(SmsNotifyService).notify_confirmation(confirmation)
        except Exception:
            logger.debug("审批短信通知失败", exc_info=True)
    except Exception:
        logger.warning("审批通知发送失败", exc_info=True)


def extract_user_query_from_state(state) -> str:
    """从 Agent 执行态取最近一条用户消息文本（复活续跑指令的上下文来源）。

    执行态里的 human 消息已拼接「长期记忆 + 当前时间」，必须剥离这些每轮变化的
    注入内容，否则续跑会把记忆摘要当成用户诉求。
    """
    try:
        messages = list((state or {}).get("messages") or []) if isinstance(state, dict) else []
        for message in reversed(messages):
            content = getattr(message, "content", None)
            if content and "human" in type(message).__name__.lower():
                return strip_turn_context(str(content))[:2000]
    except Exception:
        pass
    return ""


def build_resume_context(
    *, thread_id: str = "", user_query: str = "", subagent_id: str = ""
) -> dict:
    """复活轨道上下文（阶段 2）。

    - ``thread_id``：进程级 checkpoint 线程标识（会话开启 checkpoint 时可据此续跑、不重放已完成工具）；
    - ``user_query``：触发该轮的用户原始诉求，复活指令据此延续任务语义；
    - ``suspended``：**创建时恒为 False**（本轮仍在阻塞等待确认），由
      :func:`mark_confirmation_suspended` 在**超时挂起时**置 True
      （阶段 2b 已落地，调用方 `FunctionCallAgent._try_suspend_confirmation`）。
      `ApprovalResumeService` 据此判断是否走复活轨道：`suspended=False` 的确认
      （用户当场批准）不触发复活，避免同一工具被重复执行。

    挂起实现与创建路径共用本函数，保持单一事实源。

    ⚠️ 注释订正（2026-12-05 审计）：此前这里写「``suspended`` 当前恒为 False，
    因此复活分发器不会被触发」——那是阶段 2b 落地**之前**的口径。现在挂起已实现，
    照旧注释理解会误判「审批挂起是死功能」。
    """
    return {
        "suspended": False,
        "thread_id": str(thread_id or ""),
        "user_query": str(user_query or "")[:2000],
        # 子代理掌控链路：审批确认后复活该子代理，而不是重开主对话轮
        "subagent_id": str(subagent_id or ""),
    }


def mark_confirmation_suspended(
    confirmation_id: str,
    *,
    thread_id: str = "",
    user_query: str = "",
    subagent_id: str = "",
) -> str:
    """挂起登记（阶段 2b）：置 ``resume_context.suspended=True``，Agent 据此结束本轮。

    返回**登记时的最新状态**，供调用方收口竞态：

    - ``"suspended"``：仍在 pending，已登记挂起，调用方应结束本轮（释放 worker/流）；
    - ``"confirmed"`` / ``"cancelled"``：等待窗口耗尽的瞬间用户已作出决议，
      调用方应按该决议继续（就地执行/取消），不得再挂起；
    - ``""``：登记失败（DB 异常/记录缺失），调用方回退既有超时语义并记日志。

    ``thread_id``/``user_query`` 为空时沿用创建时写入的上下文；两者与创建路径
    共用 :func:`build_resume_context`，保证单一事实源。
    """
    try:
        from internal.extension.database_extension import db
        from internal.lib.runtime_context import app_session_scope
        from internal.model.tool_confirmation import ToolConfirmation

        with app_session_scope(), db.sync_auto_commit() as session:
            confirmation = (
                session.query(ToolConfirmation)
                .filter_by(id=confirmation_id)
                .one_or_none()
            )
            if confirmation is None:
                return ""
            latest_status = str(getattr(confirmation, "status", "") or "pending")
            if latest_status != "pending":
                return latest_status
            context = dict(getattr(confirmation, "resume_context", None) or {})
            merged = build_resume_context(
                thread_id=str(thread_id or context.get("thread_id") or ""),
                user_query=str(user_query or context.get("user_query") or ""),
                subagent_id=str(subagent_id or context.get("subagent_id") or ""),
            )
            merged["suspended"] = True
            confirmation.resume_context = merged
        return "suspended"
    except Exception:
        logger.warning(
            "登记审批挂起失败: confirmation=%s", confirmation_id, exc_info=True
        )
        return ""


def notify_confirmation_resolved(confirmation: "ToolConfirmation", *, status: str) -> None:
    """审批决议通知（仅 WS，不发推送）：其他端据此收起确认卡、刷新审批中心。"""
    try:
        owner_id = getattr(confirmation, "owner_account_id", None)
        confirmation_id = str(getattr(confirmation, "id", "") or "")
        if not owner_id or not confirmation_id:
            return
        from internal.lib.websocket_manager import ws_manager

        ws_manager.emit_to_account(
            owner_id,
            CONFIRMATION_RESOLVED_EVENT,
            {"confirmation_id": confirmation_id, "status": status},
        )
        # 统一实时通道：审批中心角标（待确认数）随决议/超时立即收敛
        from internal.service.realtime_signal_service import (
            SIGNAL_APPROVALS,
            publish_realtime_signal,
        )

        publish_realtime_signal(
            owner_id,
            SIGNAL_APPROVALS,
            {"confirmation_id": confirmation_id, "status": status, "change": "resolved"},
        )
    except Exception:
        logger.debug("审批决议通知失败", exc_info=True)


@inject
@dataclass
class ToolConfirmationService(BaseService):
    db: SQLAlchemy
    tool_invocation_audit_service: ToolInvocationAuditService = field(
        default_factory=ToolInvocationAuditService
    )

    def create_confirmation(
        self,
        *,
        account: Account,
        tool_name: str,
        risk_level: str,
        tool_input: dict,
        spent_credits: int = 0,
        reason: str = "",
        target_system: str = "",
        target_environment: str = "",
        execution_summary: str = "",
        impact_scope: str = "",
        rollback_strategy: str = "",
        audit_hint: str = "",
        conversation_id=None,
        message_id=None,
        expires_in_days: int | None = None,
        notify: bool = True,
        review_decision=None,
        source: str = "system",
        resume_context: dict | None = None,
    ) -> ToolConfirmation:
        if not audit_hint:
            audit_hint = build_non_interruptible_write_audit_hint(
                risk_level=risk_level, tool_input=tool_input
            )
        retention_days = (
            int(expires_in_days) if expires_in_days is not None else CONFIRMATION_RETENTION_DAYS
        )
        confirmation = self.create(
            ToolConfirmation,
            owner_account_id=account.id,
            tool_name=tool_name,
            risk_level=risk_level,
            # 密码/验证码等敏感入参只用于执行，不落确认记录
            tool_input=redact_tool_input(tool_name, tool_input),
            status="pending",
            spent_credits=spent_credits,
            reason=reason,
            target_system=target_system,
            target_environment=target_environment,
            execution_summary=execution_summary,
            impact_scope=impact_scope,
            rollback_strategy=rollback_strategy,
            audit_hint=audit_hint,
            conversation_id=conversation_id,
            message_id=message_id,
            resume_context=resume_context,
            expires_at=_utcnow_naive() + timedelta(days=max(1, retention_days)),
        )
        self._attach_work_item(
            confirmation,
            review_decision=review_decision,
            source=source,
            reason=reason,
            tool_input=tool_input,
        )
        # 审批中心角标实时刷新：新待办落库即推送（前端收到后立即拉取数量）。
        # 与 EffectService 的提醒投递解耦——即使 notify=False 也要让计数收敛。
        try:
            from internal.service.realtime_signal_service import (
                SIGNAL_APPROVALS,
                publish_realtime_signal,
            )

            publish_realtime_signal(
                confirmation.owner_account_id,
                SIGNAL_APPROVALS,
                {"confirmation_id": str(confirmation.id), "change": "created"},
            )
        except Exception:
            logger.debug("审批待办信号发布失败", exc_info=True)
        if notify:
            try:
                EffectService(db=self.db).enqueue(
                    KIND_DELIVER,
                    f"tool-confirmation:{confirmation.id}:notify",
                    {"confirmation_id": str(confirmation.id)},
                    order_key=f"confirmation:{confirmation.id}",
                )
            except Exception:
                logger.warning(
                    "审批提醒入队失败 confirmation=%s（审批记录仍可用）",
                    getattr(confirmation, "id", ""),
                    exc_info=True,
                )
        return confirmation

    def _attach_work_item(
        self,
        confirmation: ToolConfirmation,
        *,
        review_decision,
        source: str,
        reason: str,
        tool_input: dict,
    ) -> None:
        """为审批创建 WorkItem + Mandate；失败只记录，审批本身仍可用。"""
        try:
            work_items = WorkItemService(db=self.db, redis_client=redis_client)
            work_item = work_items.create(
                owner_account_id=confirmation.owner_account_id,
                kind=KIND_TOOL_CONFIRMATION,
                ref_id=str(confirmation.id),
                title=reason or f"确认操作：{confirmation.tool_name}",
                state=STATE_WAITING_PERSON,
                summary=confirmation.execution_summary or confirmation.reason,
                conversation_id=confirmation.conversation_id,
                message_id=confirmation.message_id,
                priority="high" if str(confirmation.risk_level) in ("high", "sensitive", "dangerous") else "normal",
                assignment={
                    "executor_kind": "approval",
                    "tool_name": confirmation.tool_name,
                    "risk_level": confirmation.risk_level,
                },
                expires_at=confirmation.expires_at,
                actor_type="system",
                reason="等待用户确认",
            )
            self.update(confirmation, work_item_id=work_item.id)
            consequence = getattr(review_decision, "consequence", None)
            if not consequence:
                consequence = resolve_consequence(confirmation.tool_name, tool_input or {}).consequence
            matched_rules = list(getattr(review_decision, "rule_hits", None) or [])
            MandateService(db=self.db).create_for_work_item(
                work_item=work_item,
                strength="inferred" if source == "proactive" else "explicit",
                scope="task",
                matched_rules=matched_rules,
                consequence=str(consequence or "unknown"),
                tool_name=confirmation.tool_name,
                expires_at=confirmation.expires_at,
            )
        except Exception:
            logger.warning(
                "创建审批工作项失败 confirmation=%s", getattr(confirmation, "id", ""), exc_info=True
            )

    def _transition_confirmation_work_item(
        self, confirmation: ToolConfirmation, state: str, reason: str, *, actor_type: str = "user"
    ) -> None:
        work_item_id = getattr(confirmation, "work_item_id", None)
        if not work_item_id:
            return
        try:
            WorkItemService(db=self.db, redis_client=redis_client).transition(
                work_item_id, state, reason, actor_type=actor_type
            )
        except Exception:
            logger.warning(
                "更新审批工作项状态失败 confirmation=%s state=%s",
                getattr(confirmation, "id", ""),
                state,
                exc_info=True,
            )

    def confirm(self, confirmation_id, account: Account) -> ToolConfirmation:
        confirmation = self._get_owned_confirmation(confirmation_id, account)
        if confirmation.status != "pending":
            return confirmation
        with self.db.auto_commit():
            confirmation.status = "confirmed"
            self._record_audit(
                confirmation, account, action="confirm", decision="approved"
            )
        # auto_commit 归还 session 后原对象属性过期脱管：重新查询拿 attached 实例，
        # 否则事件派发/续跑逻辑/路由层序列化访问属性会抛 DetachedInstanceError
        # （业务已写入但 HTTP 500——2026-10-11 用户链路实测复现）
        confirmation = self._get_owned_confirmation(confirmation_id, account)
        self._dispatch_lifecycle_event("tool.confirmed", confirmation, account)
        notify_confirmation_resolved(confirmation, status="confirmed")
        self._transition_confirmation_work_item(confirmation, STATE_DONE, "用户已确认")
        # 预执行动作：确认后由小钰代劳（当前仅低风险、可回滚动作）
        if confirmation.tool_name == "proactive_action":
            try:
                from internal.service.proactive_action_service import (
                    ProactiveActionService,
                )

                ProactiveActionService(db=self.db).execute(confirmation)
            except Exception:
                logger.warning("预执行动作执行失败（不影响确认）", exc_info=True)
            # execute 内部 auto_commit 会 detach 实例，重新查询供路由层序列化
            confirmation = self._get_owned_confirmation(confirmation_id, account)
        # 阶段 2 轨道（默认惰性）：挂起态确认后尝试续跑。未启用/未挂起/异常都跳过，
        # 不影响确认本身；与现有「Agent 阻塞等待」并存时由双保险杜绝重复执行。
        try:
            from internal.service.approval_resume_service import ApprovalResumeService

            ApprovalResumeService(db=self.db).maybe_resume(confirmation)
        except Exception:
            logger.warning("审批续跑分发调用失败（不影响确认）", exc_info=True)
        return confirmation

    def cancel(self, confirmation_id, account: Account) -> ToolConfirmation:
        confirmation = self._get_owned_confirmation(confirmation_id, account)
        if confirmation.status != "pending":
            return confirmation
        with self.db.auto_commit():
            confirmation.status = "cancelled"
            self._record_audit(
                confirmation, account, action="cancel", decision="cancelled"
            )
        # 同 confirm：重查询拿 attached 实例（避免路由层序列化 500）
        confirmation = self._get_owned_confirmation(confirmation_id, account)
        self._transition_confirmation_work_item(confirmation, STATE_CANCELLED, "用户取消")
        self._dispatch_lifecycle_event("tool.cancelled", confirmation, account)
        notify_confirmation_resolved(confirmation, status="cancelled")
        return confirmation

    def _dispatch_lifecycle_event(
        self,
        event_type: str,
        confirmation: ToolConfirmation,
        account: Account,
    ) -> None:
        """推送工具确认生命周期事件到外部端点（HMAC 签名，最佳努力）。"""
        webhook_url = str(os.getenv("OUTBOUND_WEBHOOK_URL") or "").strip()
        webhook_secret = str(os.getenv("OUTBOUND_WEBHOOK_SECRET") or "").strip()
        if not webhook_url or not webhook_secret:
            return
        try:
            from internal.core.agent.adapters.hermes.outbound_webhook import (
                build_event,
                deliver_webhook,
            )

            event = build_event(
                event_type=event_type,
                subject_type="tool_confirmation",
                subject_id=str(confirmation.id),
                payload={
                    "tool_name": confirmation.tool_name,
                    "status": confirmation.status,
                    "risk_level": confirmation.risk_level,
                    "owner_account_id": str(account.id),
                    "execution_summary": str(confirmation.execution_summary or ""),
                },
            )
            threading.Thread(
                target=deliver_webhook,
                args=(webhook_url, webhook_secret, event),
                daemon=True,
            ).start()
        except Exception:
            logger.warning("推送工具确认 webhook 失败，不影响主流程", exc_info=True)

    def _record_audit(self, confirmation, account, *, action: str, decision: str) -> None:
        try:
            self.tool_invocation_audit_service.record(
                account_id=str(account.id),
                tool_name=confirmation.tool_name,
                risk_level=confirmation.risk_level,
                input_data=confirmation.tool_input or {},
                action=action,
                decision=decision,
                resource_id=str(confirmation.id),
                commit=False,
            )
        except Exception:
            logger.warning("记录工具确认审计日志失败", exc_info=True)

    def expire_stale_confirmations(self, limit: int = 200) -> dict:
        """兜底扫描（定时任务调用）：① 到期未决 → 取消；② 超期已决议 → 物理清理。

        语义边界：**绝不自动继续**——超时只取消；用户在审批中心/会话里重新发起即可。
        逐个取消（而非批量 UPDATE）以便逐条广播决议事件，让各端收起确认卡。
        清理只针对**已决议且超期**的记录（见 CONFIRMATION_HISTORY_RETENTION_DAYS），
        决议留痕在审计表，不因清理而丢失。
        """
        now = _utcnow_naive()
        rows = (
            self.db.session.query(ToolConfirmation)
            .filter(
                ToolConfirmation.status == "pending",
                ToolConfirmation.expires_at.isnot(None),
                ToolConfirmation.expires_at <= now,
            )
            .order_by(ToolConfirmation.expires_at.asc())
            .limit(max(1, int(limit)))
            .all()
        )
        expired = 0
        for row in rows:
            try:
                current_reason = str(row.reason or "")
                self.update(row, status="cancelled", reason=(current_reason + "（审批超时自动取消）")[:2000])
                self._transition_confirmation_work_item(row, STATE_CANCELLED, "审批超时自动取消")
                notify_confirmation_resolved(row, status="cancelled")
                expired += 1
            except Exception:
                logger.warning("审批超时取消失败 confirmation=%s", getattr(row, "id", ""), exc_info=True)
        purged = self._purge_resolved_history()
        if expired or purged:
            logger.info(
                "审批兜底扫描完成 expired=%s scanned=%s purged=%s",
                expired, len(rows), purged,
            )
        return {"expired": expired, "scanned": len(rows), "purged": purged}

    def _purge_resolved_history(self) -> int:
        """物理清理超期的已决议记录（保留最近 CONFIRMATION_HISTORY_RETENTION_DAYS 天）。"""
        try:
            cutoff = _utcnow_naive() - timedelta(days=CONFIRMATION_HISTORY_RETENTION_DAYS)
            deleted = (
                self.db.session.query(ToolConfirmation)
                .filter(
                    ToolConfirmation.status.in_(("confirmed", "cancelled")),
                    ToolConfirmation.created_at < cutoff,
                )
                .delete(synchronize_session=False)
            )
            self.db.session.commit()
            return int(deleted or 0)
        except Exception:
            logger.warning("清理超期审批记录失败", exc_info=True)
            rollback = getattr(self.db.session, "rollback", None)
            if callable(rollback):
                try:
                    rollback()
                except Exception:
                    logger.debug("清理失败后的回滚也失败（忽略）", exc_info=True)
            return 0

    def list_confirmations(
        self,
        account: Account,
        status: str = "",
        current_page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[ToolConfirmation], "Paginator"]:
        """分页列出审批记录（审批中心列表）。

        审批历史会持续累积，必须分页；返回 (rows, paginator)，由路由层序列化
        items + total。page_size 上限与 `PaginatorReq` 保持一致（50）。
        """
        from pkg.paginator import Paginator

        query = self.db.session.query(ToolConfirmation).filter_by(
            owner_account_id=account.id
        )
        if status:
            query = query.filter(ToolConfirmation.status == status)
        paginator = Paginator(self.db)
        paginator.current_page = max(1, int(current_page or 1))
        paginator.page_size = min(50, max(1, int(page_size or 20)))
        rows = paginator.paginate(
            query.order_by(ToolConfirmation.created_at.desc())
        )
        self._attach_conversation_names(rows)
        return rows, paginator

    def _attach_conversation_names(self, rows) -> None:
        """给审批记录附来源会话名（供审批中心展示「来自哪个会话」）。

        轻量附加属性：schema 层按属性读取，不改表结构；会话已删时为空串。
        """
        conv_ids = [c.conversation_id for c in rows if c.conversation_id]
        if not conv_ids:
            return
        from internal.model import Conversation

        name_map = {
            cid: name
            for cid, name in self.db.session.query(Conversation.id, Conversation.name)
            .filter(Conversation.id.in_(conv_ids))
            .all()
        }
        for c in rows:
            setattr(c, "conversation_name", name_map.get(c.conversation_id) or "")

    def get_confirmation(
        self,
        confirmation_id,
        account: Account,
    ) -> ToolConfirmation:
        return self._get_owned_confirmation(confirmation_id, account)

    def _get_owned_confirmation(self, confirmation_id, account: Account) -> ToolConfirmation:
        confirmation = (
            self.db.session.query(ToolConfirmation)
            .filter_by(id=confirmation_id)
            .one_or_none()
        )
        if confirmation is None or confirmation.owner_account_id != account.id:
            raise NotFoundException("工具确认记录不存在")
        return confirmation
