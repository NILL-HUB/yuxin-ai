"""腾讯云短信回复回调路由（公开、无用户 JWT）：用户回复短信 → 决议 / 意见注入。

鉴权：**路径密钥**（``callback_secret``，admin 短信配置自动生成，需填进腾讯云控制台
的「回复回调配置」——该配置每个腾讯云账号仅允许 1 个 URL）。secret 以常数时间比较。

响应策略：一律 200（业务结果在 body 中），避免腾讯云侧重试风暴；secret 错误 403
（不泄露正确值）；未绑定账号/无法解析的内容静默接受（不回短信，避免连环对话与费用）。

腾讯云回调报文字段以官方文档为准（``PhoneNumber`` / ``ReplyContent``）；
此处宽容解析多个候选键名，解析不到即静默接受。
"""

import hmac
import logging

from quart import Response, request

from app.http.support import _ok

logger = logging.getLogger(__name__)

_registered = False


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.post("/sms/tx-callback/<string:callback_secret>")
    async def async_sms_tencent_reply_callback(callback_secret: str) -> Response:
        """腾讯云「回复回调」入口：短信上行 → 短码决议 / 自由文本注入会话。"""
        from app.http import asgi_app as a
        from internal.service.sms_service import SmsService

        cfg = await a._to_thread(a._get_service(SmsService).get_config)
        expected = str(cfg.get("callback_secret") or "")
        supplied = str(callback_secret or "")
        if not expected or not hmac.compare_digest(supplied, expected):
            return a._json_resp(
                code="forbidden", message="invalid callback secret", data=None, status=403
            )
        # 「未配置即停机」：审批通道未就绪（未配置通知模板）时不处理任何上行，
        # 防止"只配验证码"的场景意外打开决议/注入链路（就绪判据单一权威在 SmsService）
        ready = await a._to_thread(a._get_service(SmsService).is_notification_ready)
        if not ready:
            return _ok({"accepted": True, "handled": False, "reason": "channel_disabled"})

        payload = await request.get_json(force=True, silent=True) or {}
        phone = str(
            payload.get("PhoneNumber") or payload.get("phone") or payload.get("Mobile") or ""
        ).strip()
        content = str(
            payload.get("ReplyContent") or payload.get("content") or payload.get("Reply") or ""
        ).strip()
        if not phone or not content:
            # 结构不符（或在腾讯云控制台的"回调测试"）：接受但不处理
            return _ok({"accepted": True, "handled": False, "reason": "malformed_payload"})

        from internal.service.sms_reply_service import SmsReplyService

        result = await a._to_thread(
            a._get_service(SmsReplyService).handle_inbound, phone, content
        )
        logger.info(
            "短信上行处理 phone=%s ok=%s reason=%s",
            phone[:3] + "****" + phone[-4:] if len(phone) > 7 else "***",
            result.get("ok"),
            result.get("reason", ""),
        )
        return _ok(
            {
                "accepted": True,
                "handled": bool(result.get("ok")),
                "reason": result.get("reason", ""),
                "resolved": result.get("resolved", ""),
                "injected": result.get("injected", False),
            }
        )
