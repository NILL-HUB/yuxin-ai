"""短信审批通知服务（腾讯云）：审批创建后的短信通道。

定位 = **提醒与决策通道**：只发「审批待决议」一类事件（低频、高价值、模板化），
受「通道配置 × 用户开关 × 手机号已验证 × 24 小时频控」四重门控；
任何失败只记录不抛出（通知是旁路能力，主链路是 DB 记录 + Agent 轮询状态）。

**模板策略（与频控现实对齐——同一手机号日总量有限，不做逐事件轰炸）**：
- 恰 1 条 pending → 单条模板（含「回复 Y 同意 / N 拒绝」引导）——回复零歧义，可快捷决议；
- ≥2 条 pending → 聚合模板（「您有 N 项待确认，打开 App 处理」）——多条并存时快捷回复语义不明，
  系统防呆不处理（见 sms_reply_service 零歧义决议）；聚合提醒不引导回复；
- 聚合模板未配置 → 跳过（不降级用单条模板，避免变量错配）。

频控锚点用 ``tool_confirmation.sms_notified_at``（24 小时窗口计数），天然可审计、进程重启不丢。
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from internal.lib.helper import utc_now_naive

logger = logging.getLogger(__name__)

# 24 小时窗口内的发送上限（审批低频；上限用于防轰炸与投诉封号）
DEFAULT_DAILY_LIMIT = 5
SUMMARY_MAX_LENGTH = 20


class SmsNotifyService:
    """审批短信通知编排（门控 → 渲染 → 发送 → 频控锚点）。"""

    def __init__(self, session=None):
        from internal.extension.database_extension import db

        self.session = session or db.session

    # ------------------------------------------------------------ 门控

    def _channel_ready(self) -> tuple[bool, str]:
        try:
            from internal.service.sms_service import SmsService

            cfg = SmsService(session=self.session).get_config()
            if not cfg["provider"]:
                return False, "sms_not_configured"
            if not str(cfg.get("notification_template_code") or "").strip():
                return False, "notification_template_missing"
            return True, ""
        except Exception:
            logger.warning("短信通道状态检查失败", exc_info=True)
            return False, "channel_check_failed"

    def _recent_sent_count(self, account_id: Any) -> int:
        from internal.model.tool_confirmation import ToolConfirmation

        window_start = utc_now_naive() - timedelta(hours=24)
        return (
            self.session.query(ToolConfirmation)
            .filter(
                ToolConfirmation.owner_account_id == account_id,
                ToolConfirmation.sms_notified_at.isnot(None),
                ToolConfirmation.sms_notified_at >= window_start,
            )
            .count()
        )

    def _pending_count(self, account_id: Any) -> int:
        from internal.model.tool_confirmation import ToolConfirmation

        return (
            self.session.query(ToolConfirmation)
            .filter(
                ToolConfirmation.owner_account_id == account_id,
                ToolConfirmation.status == "pending",
            )
            .count()
        )

    # ------------------------------------------------------------ 对外入口

    def notify_confirmation(self, confirmation: Any) -> dict:
        """审批创建后的短信通知（best-effort；返回结构化结果供日志与测试断言）。"""
        try:
            owner_id = getattr(confirmation, "owner_account_id", None)
            confirmation_id = str(getattr(confirmation, "id", "") or "")
            if not owner_id or not confirmation_id:
                return {"ok": False, "skipped": True, "reason": "missing_fields"}

            ready, reason = self._channel_ready()
            if not ready:
                return {"ok": False, "skipped": True, "reason": reason}

            from internal.model.account import Account

            account = self.session.query(Account).filter(Account.id == owner_id).one_or_none()
            if account is None:
                return {"ok": False, "skipped": True, "reason": "account_not_found"}
            if not bool(getattr(account, "sms_notify_enabled", False)):
                return {"ok": False, "skipped": True, "reason": "user_disabled"}
            phone = str(getattr(account, "phone", "") or "").strip()
            if not phone:
                return {"ok": False, "skipped": True, "reason": "no_phone"}
            if getattr(account, "phone_verified_at", None) is None:
                return {"ok": False, "skipped": True, "reason": "phone_unverified"}

            if self._recent_sent_count(owner_id) >= DEFAULT_DAILY_LIMIT:
                return {"ok": False, "skipped": True, "reason": "rate_limited"}

            summary = str(
                getattr(confirmation, "execution_summary", "")
                or getattr(confirmation, "reason", "")
                or getattr(confirmation, "tool_name", "")
                or "一项操作"
            ).strip()

            from internal.service.sms_service import SmsService

            sms = SmsService(session=self.session)
            pending_count = self._pending_count(owner_id)
            if pending_count <= 1:
                # 单条待决：可快捷决议（回复零歧义，见 sms_reply_service）
                if len(summary) > SUMMARY_MAX_LENGTH:
                    summary = summary[: SUMMARY_MAX_LENGTH - 1] + "…"
                sms.send_notification(phone, {"1": summary})
                kind = "single"
            else:
                # 多条待决：聚合提醒（不引导快捷回复——多条并存回复语义不明，系统防呆不处理）
                aggregate_template = str(
                    sms.get_config().get("aggregate_template_code") or ""
                ).strip()
                if not aggregate_template:
                    return {"ok": False, "skipped": True, "reason": "aggregate_template_missing"}
                sms.send_notification(
                    phone, {"1": str(pending_count)}, template_code=aggregate_template
                )
                kind = "aggregate"

            # 发送成功才写频控锚点（失败可重试；两种模板统一计入 24h 频控）
            try:
                confirmation.sms_notified_at = utc_now_naive()
                self.session.commit()
            except Exception:
                self.session.rollback()
                logger.debug("短信频控锚点写入失败", exc_info=True)
            return {
                "ok": True,
                "skipped": False,
                "reason": "",
                "kind": kind,
                "pending_count": pending_count,
            }
        except Exception as exc:
            logger.warning(
                "审批短信通知失败 confirmation=%s", getattr(confirmation, "id", ""), exc_info=True
            )
            return {"ok": False, "skipped": False, "reason": f"send_failed: {exc}"}
