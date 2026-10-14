"""短信审批通知服务（腾讯云）：审批创建后的短信通道。

定位 = **决策通道**：只发「审批待决议」一类事件（低频、高价值、模板化），
受「通道配置 × 用户开关 × 手机号已验证 × 24 小时频控」四重门控；
任何失败只记录不抛出（通知是旁路能力，主链路是 DB 记录 + Agent 轮询状态）。

短码安全：短码 = confirmation uuid 的 hex 前 6 位；短信模板要求用户回复
``Y{短码}``/``N{短码}`` 精确匹配——多待决审批并存时回复裸 ``Y`` 不决议任何一条，
避免「在等 A 却批了 B」的误批。频控锚点用 ``tool_confirmation.sms_notified_at``
（24 小时窗口计数），天然可审计、进程重启不丢。
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from internal.lib.helper import utc_now_naive

logger = logging.getLogger(__name__)

# 24 小时窗口内的发送上限（审批低频，上限仅防轰炸与投诉封号）
DEFAULT_DAILY_LIMIT = 5
SHORT_CODE_LENGTH = 6
SUMMARY_MAX_LENGTH = 20


def short_code_for(confirmation_id: str) -> str:
    """审批短码：uuid hex 前 6 位（小写）。按账号维度使用，单账号并发待决数极小，
    碰撞概率可忽略；上行解析时以「手机号→账号」为域做匹配，跨账号不冲突。"""
    return str(confirmation_id or "").replace("-", "")[:SHORT_CODE_LENGTH].lower()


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
            if len(summary) > SUMMARY_MAX_LENGTH:
                summary = summary[: SUMMARY_MAX_LENGTH - 1] + "…"
            short_code = short_code_for(confirmation_id)

            from internal.service.sms_service import SmsService

            SmsService(session=self.session).send_notification(
                phone, {"1": summary, "2": short_code}
            )

            # 发送成功才写频控锚点（失败可重试）
            try:
                confirmation.sms_notified_at = utc_now_naive()
                self.session.commit()
            except Exception:
                self.session.rollback()
                logger.debug("短信频控锚点写入失败", exc_info=True)
            return {"ok": True, "skipped": False, "reason": "", "short_code": short_code}
        except Exception as exc:
            logger.warning(
                "审批短信通知失败 confirmation=%s", getattr(confirmation, "id", ""), exc_info=True
            )
            return {"ok": False, "skipped": False, "reason": f"send_failed: {exc}"}
