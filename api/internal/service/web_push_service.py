"""Web Push 订阅与发送（浏览器 / PWA）。

定位：与原生推送（个推/友盟，按 device_token）并列的第三通道，按**订阅三元组**
（endpoint + p256dh + auth）寻址。iOS 16.4+ 与海外 Android 的 Chrome/Firefox 可用；
国内 Android 的 Chrome 走 FCM 通常不可达（产品上由 Android 被控端 App 的原生推送承接）。

安全与可靠性约束：
- VAPID 私钥只存服务端（加密），公钥可下发前端；
- 推送负载只放通知标题/正文/深链与必要业务字段，不放敏感数据（推送服务可见密文但客户端可解）；
- 410/404 视为订阅永久失效（浏览器卸载/清理），直接停用；其它错误累计 5 次停用；
- 发送失败不抛异常（推送是旁路能力，不阻断审批/任务主流程）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from internal.extension.database_extension import db
from internal.model import WebPushSubscription
from .push_config_service import PushConfigService

logger = logging.getLogger(__name__)

# 触发失败的累计阈值（非 410/404）
MAX_FAILURES = 5
# 推送 TTL：浏览器离线时在其推送服务端保留的时长（秒）
DEFAULT_TTL_SECONDS = 3600
# 单次发送超时（pywebpush 默认 30s，显式收窄避免拖慢审批主链路）
DEFAULT_TIMEOUT_SECONDS = 10


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(str(endpoint or "").encode("utf-8")).hexdigest()


def _normalize_platform(user_agent: str) -> str:
    ua = str(user_agent or "").lower()
    if "iphone" in ua or "ipad" in ua or "ios" in ua:
        return "ios"
    if "android" in ua:
        return "android"
    return "desktop"


class WebPushService:
    def __init__(self, session=None, config_service: PushConfigService | None = None):
        self.session = session or db.session
        self.config_service = config_service or PushConfigService(self.session)

    # ------------------------------------------------------------------ 订阅

    def subscribe(
        self,
        account_id: Any,
        *,
        endpoint: str,
        p256dh: str,
        auth: str,
        user_agent: str = "",
    ) -> dict:
        """登记/刷新一个浏览器订阅（按 account + endpoint_hash 幂等 upsert）。"""
        endpoint = str(endpoint or "").strip()
        p256dh = str(p256dh or "").strip()
        auth = str(auth or "").strip()
        if not endpoint or not p256dh or not auth:
            raise ValueError("订阅参数不完整（endpoint / p256dh / auth）")
        if not endpoint.startswith("https://"):
            raise ValueError("订阅 endpoint 必须是 https")

        # 首次订阅时确保 VAPID 存在（否则前端拿不到公钥）
        self.config_service.ensure_vapid_keys()

        account_uuid = account_id
        if not isinstance(account_uuid, UUID):
            account_uuid = UUID(str(account_uuid))
        endpoint_hash = _endpoint_hash(endpoint)
        row = (
            self.session.query(WebPushSubscription)
            .filter(
                WebPushSubscription.account_id == account_uuid,
                WebPushSubscription.endpoint_hash == endpoint_hash,
            )
            .one_or_none()
        )
        if row is None:
            row = WebPushSubscription(
                account_id=account_uuid,
                endpoint=endpoint,
                endpoint_hash=endpoint_hash,
            )
            self.session.add(row)
        row.p256dh = p256dh[:512]
        row.auth = auth[:256]
        row.user_agent = str(user_agent or "")[:1024]
        row.platform = _normalize_platform(user_agent)[:32]
        row.active = True
        row.failure_count = 0
        row.last_error = ""
        row.updated_at = _utcnow_naive()
        self.session.commit()
        return {
            "id": str(row.id),
            "platform": row.platform,
            "active": bool(row.active),
        }

    def unsubscribe(self, account_id: Any, *, endpoint: str = "") -> dict:
        """退订：指定 endpoint 时只停用该条；空 endpoint 时停用该账号全部订阅。"""
        account_uuid = account_id if isinstance(account_id, UUID) else UUID(str(account_id))
        query = self.session.query(WebPushSubscription).filter(
            WebPushSubscription.account_id == account_uuid,
            WebPushSubscription.active.is_(True),
        )
        if endpoint:
            query = query.filter(WebPushSubscription.endpoint_hash == _endpoint_hash(endpoint))
        rows = query.all()
        for row in rows:
            row.active = False
            row.updated_at = _utcnow_naive()
        self.session.commit()
        return {"removed": len(rows)}

    def list_subscriptions(self, account_id: Any) -> list[dict]:
        """账号的订阅列表（不下发 endpoint 全文，只给平台与状态）。"""
        account_uuid = account_id if isinstance(account_id, UUID) else UUID(str(account_id))
        rows = (
            self.session.query(WebPushSubscription)
            .filter(WebPushSubscription.account_id == account_uuid)
            .order_by(WebPushSubscription.created_at.desc())
            .all()
        )
        return [
            {
                "id": str(row.id),
                "platform": row.platform or "",
                "active": bool(row.active),
                "failure_count": int(row.failure_count or 0),
                "last_success_at": int(row.last_success_at.replace(tzinfo=UTC).timestamp())
                if row.last_success_at
                else None,
                "created_at": int(row.created_at.replace(tzinfo=UTC).timestamp())
                if row.created_at
                else None,
            }
            for row in rows
        ]

    # ------------------------------------------------------------------ 发送

    def notify_account(
        self,
        account_id: Any,
        *,
        title: str,
        body: str,
        click_url: str = "",
        data: dict | None = None,
    ) -> dict:
        """向账号所有活跃订阅推送（失败不抛异常）。"""
        try:
            config = self.config_service.get_runtime_config()
        except Exception:
            logger.warning("Web Push 配置读取失败，跳过", exc_info=True)
            return {"ok": False, "skipped": True, "reason": "config_unavailable", "results": []}
        webpush_cfg = dict(config.get("webpush") or {})
        if not bool(webpush_cfg.get("enabled")):
            return {"ok": True, "skipped": True, "reason": "disabled", "results": []}
        private_key = str(webpush_cfg.get("private_key") or "")
        if not private_key:
            return {"ok": True, "skipped": True, "reason": "vapid_missing", "results": []}

        account_uuid = account_id if isinstance(account_id, UUID) else UUID(str(account_id))
        rows = (
            self.session.query(WebPushSubscription)
            .filter(
                WebPushSubscription.account_id == account_uuid,
                WebPushSubscription.active.is_(True),
            )
            .all()
        )
        if not rows:
            return {"ok": True, "skipped": True, "reason": "no_subscription", "results": []}

        payload = {
            "title": str(title or "")[:120],
            "body": str(body or "")[:500],
            "url": str(click_url or ""),
            "data": data or {},
            "ts": int(_utcnow_naive().timestamp()),
        }
        results = []
        for row in rows:
            ok, detail, status_code = self._send_one(
                row, payload, private_key=private_key, subject=str(webpush_cfg.get("subject") or "")
            )
            self._record_result(row, ok=ok, detail=detail, status_code=status_code)
            results.append({"subscription": str(row.id), "platform": row.platform, "ok": ok, "detail": detail})
        return {"ok": any(item["ok"] for item in results), "skipped": False, "reason": "", "results": results}

    def send_test(self, account_id: Any, *, title: str = "钰见我测试推送", body: str = "如果你收到这条消息，说明 Web Push 配置成功。") -> dict:
        return self.notify_account(
            account_id,
            title=title,
            body=body,
            click_url="/",
            data={"kind": "webpush_test"},
        )

    def _send_one(
        self,
        row: WebPushSubscription,
        payload: dict,
        *,
        private_key: str,
        subject: str,
    ) -> tuple[bool, str, int]:
        try:
            from py_vapid import Vapid
            from pywebpush import webpush

            # pywebpush 2.x 的 `vapid_private_key` 字符串会被当作**文件路径**，
            # PEM 内容必须转成 Vapid 实例传入（否则报 "Could not deserialize key data"）。
            if private_key.lstrip().startswith("-----BEGIN"):
                vapid = Vapid.from_pem(private_key.encode("utf-8"))
            else:
                vapid = private_key  # 兼容：调用方直接给了 Vapid 或路径
            webpush(
                subscription_info={
                    "endpoint": row.endpoint,
                    "keys": {"p256dh": row.p256dh, "auth": row.auth},
                },
                data=json.dumps(payload, ensure_ascii=False),
                vapid_private_key=vapid,
                vapid_claims={"sub": subject or "mailto:no-reply@yujianwo.local"},
                ttl=DEFAULT_TTL_SECONDS,
                timeout=DEFAULT_TIMEOUT_SECONDS,
            )
            return True, "", 200
        except Exception as exc:
            status_code = 0
            response = getattr(exc, "response", None)
            if response is not None:
                status_code = int(getattr(response, "status_code", 0) or 0)
            detail = str(exc)[:300]
            logger.warning(
                "Web Push 发送失败 subscription=%s status=%s detail=%s",
                row.id,
                status_code or "-",
                detail,
            )
            return False, detail, status_code

    def _record_result(
        self, row: WebPushSubscription, *, ok: bool, detail: str, status_code: int
    ) -> None:
        now = _utcnow_naive()
        if ok:
            row.failure_count = 0
            row.last_error = ""
            row.last_success_at = now
        elif status_code in (404, 410):
            # 订阅永久失效（浏览器清理/卸载）：直接停用，后续不再尝试
            row.active = False
            row.last_error = f"endpoint gone ({status_code})"
        else:
            row.failure_count = int(row.failure_count or 0) + 1
            row.last_error = detail[:1000]
            if row.failure_count >= MAX_FAILURES:
                row.active = False
        row.updated_at = now
        self.session.commit()
