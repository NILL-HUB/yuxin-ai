"""主动动态通道分级投递（P3-14）。

分级与 ``ProactiveFeedService.DELIVERY_LEVELS`` 一一对应：

===== ======== ==========================================================
等级  名称     投递行为
===== ======== ==========================================================
0     silent   不投递（影子记录，仅用于统计与调参）
1     feed     只落库（动态流，用户回到页面才能看到）
2     notify   落库 + 站内实时提醒（WebSocket，前端 toast）
3     strong   落库 + 站内实时提醒且**要求用户确认**（前端常驻提示）
===== ======== ==========================================================

约束：
    - 投递是旁路：任何通道失败只记录、不抛出，绝不影响业务主流程；
    - 无通道可用时降级而不是报错（无 APP → 无 push 通道；无 WS 连接 → 只落库）；
    - 实际投递结果写回 ``payload["delivery"]``，用于用户端解释「为什么没收到」
      与 admin 观测通道健康度。
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Optional

import logging

logger = logging.getLogger(__name__)

DELIVERY_LEVEL_SILENT = 0
DELIVERY_LEVEL_FEED = 1
DELIVERY_LEVEL_NOTIFY = 2
DELIVERY_LEVEL_STRONG = 3

MAX_DELIVERY_LEVEL = DELIVERY_LEVEL_STRONG

# 站内实时提醒的事件名与房间前缀（前端 hook 必须与此保持一致）
PROACTIVE_FEED_EVENT = "proactive_feed_notification"
PROACTIVE_FEED_ROOM_PREFIX = "proactive:"


def proactive_feed_room(account_id: Any) -> str:
    """账号维度的主动动态房间键（订阅端与投递端共用，禁止各自拼接）。"""
    return f"{PROACTIVE_FEED_ROOM_PREFIX}{account_id}"


@dataclass
class DeliveryOutcome:
    """一次投递的通道结果（可直接序列化进 payload）。"""

    level: int
    channels: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)

    def as_payload(self) -> dict:
        return {
            "level": self.level,
            "channels": list(self.channels),
            "skipped": dict(self.skipped),
            "at": datetime.now(UTC).isoformat(),
        }


class ProactiveDeliveryService:
    """按等级把一条主动动态投递到可用通道（单一权威）。"""

    def __init__(self, session=None):
        from internal.extension.database_extension import db

        self.session = session or db.session

    # ------------------------------------------------------------------
    # 对外入口
    # ------------------------------------------------------------------

    def deliver(self, item: Any, level: Optional[int] = None) -> DeliveryOutcome:
        """投递一条动态；``level`` 为空时读取 ``payload["delivery_level"]``。"""
        resolved = self._resolve_level(item, level)
        if resolved <= DELIVERY_LEVEL_SILENT:
            return DeliveryOutcome(level=DELIVERY_LEVEL_SILENT)

        # L1 起：动态流本身即通道（记录已由 publish 落库）
        outcome = DeliveryOutcome(level=resolved, channels=["in_app"])

        if resolved >= DELIVERY_LEVEL_NOTIFY:
            ok, reason = self._deliver_ws(item, resolved)
            if ok:
                outcome.channels.append("ws")
            else:
                outcome.skipped["ws"] = reason
            # 邮件通道：APP 推送需资质、短信风控严格，邮件是当前最易落地的可达方式。
            # 开关/收件人/发信参数统一由 mail_config 管理；失败只记录，不影响动态落库。
            email_ok, email_reason = self._deliver_email(item)
            if email_ok:
                outcome.channels.append("email")
            elif email_reason:
                outcome.skipped["email"] = email_reason

        self._record(item, outcome)
        return outcome

    # ------------------------------------------------------------------
    # 等级解析
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_level(item: Any, level: Optional[int]) -> int:
        status = str(getattr(item, "status", "") or "")
        if status == "shadow":
            return DELIVERY_LEVEL_SILENT
        if level is None:
            payload = getattr(item, "payload", None) or {}
            try:
                level = int(payload.get("delivery_level", DELIVERY_LEVEL_FEED) or 0)
            except (TypeError, ValueError):
                level = DELIVERY_LEVEL_FEED
        try:
            resolved = int(level)
        except (TypeError, ValueError):
            resolved = DELIVERY_LEVEL_FEED
        return max(DELIVERY_LEVEL_SILENT, min(resolved, MAX_DELIVERY_LEVEL))

    # ------------------------------------------------------------------
    # 通道实现
    # ------------------------------------------------------------------

    def _deliver_ws(self, item: Any, level: int) -> tuple[bool, str]:
        account_id = getattr(item, "owner_account_id", None)
        if not account_id:
            return False, "missing_account"
        try:
            from internal.lib.websocket_manager import ws_manager

            ws_manager.emit_notification_to_user(
                proactive_feed_room(account_id),
                {
                    "id": str(getattr(item, "id", "") or ""),
                    "kind": getattr(item, "kind", "") or "system",
                    "title": getattr(item, "title", "") or "",
                    "summary": getattr(item, "summary", "") or "",
                    "reason": getattr(item, "reason", "") or "",
                    "priority": getattr(item, "priority", "") or "normal",
                    "level": level,
                    "requires_ack": level >= DELIVERY_LEVEL_STRONG,
                    "created_at": self._iso(getattr(item, "created_at", None)),
                },
                event=PROACTIVE_FEED_EVENT,
            )
            return True, ""
        except Exception as exc:  # 通道不可用 → 降级为纯动态流
            logger.warning("主动动态 WS 投递失败: %s", exc, exc_info=True)
            return False, "ws_unavailable"

    def _deliver_email(self, item: Any) -> tuple[bool, str]:
        """邮件通道（单一实现：ProactiveEmailService.notify）。"""
        try:
            from internal.service.proactive_email_service import (
                ProactiveEmailService,
            )

            return ProactiveEmailService(session=self.session).notify(item)
        except Exception:
            logger.warning("主动动态邮件投递失败", exc_info=True)
            return False, "email_unavailable"

    @staticmethod
    def _iso(value: Any) -> str:
        if isinstance(value, datetime):
            return value.replace(tzinfo=value.tzinfo or UTC).isoformat()
        return ""

    # ------------------------------------------------------------------
    # 结果回写
    # ------------------------------------------------------------------

    def _record(self, item: Any, outcome: DeliveryOutcome) -> None:
        """把通道结果写回 payload；失败只告警（观测价值不高于主流程）。"""
        try:
            payload = dict(getattr(item, "payload", None) or {})
            payload["delivery"] = outcome.as_payload()
            item.payload = payload
            self.session.add(item)
            self.session.commit()
        except Exception:
            logger.warning("主动动态投递结果回写失败", exc_info=True)
            try:
                self.session.rollback()
            except Exception:
                pass
