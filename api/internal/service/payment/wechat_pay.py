"""微信支付 V3 适配器（Native 扫码支付）。

配置项（管理端「系统配置-支付配置」）：
  app_id            微信开放平台 / 公众号 AppID（明文）
  mch_id            微信支付商户号（密文保存）
  serial_no         商户 API 证书序列号（密文保存）
  private_key       商户 API 私钥（PKCS8 PEM，密文保存）
  api_v3_key        APIv3 密钥（32 位，密文保存）
  platform_public_key 微信支付平台证书公钥（PEM，密文保存；可选，配置后回调将做完整验签）
  notify_url        支付结果通知地址（明文；不填则使用 PAY_NOTIFY_BASE_URL 拼接）
"""
import base64
import json
import os
import time
import uuid
from urllib.parse import quote

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from internal.exception import FailException
from internal.service.payment.protocol import (
    PaymentChannelNotConfigured,
    PaymentGatewayProtocol,
    PaymentRefundError,
)

WECHAT_API_BASE = "https://api.mch.weixin.qq.com"
USER_AGENT = "yujianwo-payment/1.0"


def _load_private_key(pem: str):
    return serialization.load_pem_private_key(pem.encode("utf-8"), password=None)


def _load_public_key(pem: str):
    return serialization.load_pem_public_key(pem.encode("utf-8"))


def rsa_sign(private_key_pem: str, message: str) -> str:
    key = _load_private_key(private_key_pem)
    signature = key.sign(message.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(signature).decode("utf-8")


def rsa_verify(public_key_pem: str, message: str, signature_b64: str) -> bool:
    try:
        key = _load_public_key(public_key_pem)
        key.verify(
            base64.b64decode(signature_b64),
            message.encode("utf-8"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return True
    except Exception:
        return False


def _decrypt_resource(ciphertext_b64: str, nonce_b64: str, associated_data: str, api_v3_key: str) -> dict:
    aesgcm = AESGCM(api_v3_key.encode("utf-8"))
    plaintext = aesgcm.decrypt(
        base64.b64decode(nonce_b64),
        base64.b64decode(ciphertext_b64),
        associated_data.encode("utf-8"),
    )
    return json.loads(plaintext.decode("utf-8"))


def _authorization(method: str, url_path: str, body: str, config: dict) -> str:
    timestamp = str(int(time.time()))
    nonce = uuid.uuid4().hex
    canonical = f"{method}\n{url_path}\n{timestamp}\n{nonce}\n{body}\n"
    signature = rsa_sign(config["private_key"], canonical)
    auth = (
        'WECHATPAY2-SHA256-RSA2048 mchid="{mchid}",nonce_str="{nonce}",'
        'signature="{signature}",timestamp="{timestamp}",serial_no="{serial_no}"'
    ).format(
        mchid=config["mch_id"],
        nonce=nonce,
        signature=signature,
        timestamp=timestamp,
        serial_no=config["serial_no"],
    )
    return auth


def _notify_url(config: dict) -> str:
    value = (config.get("notify_url") or "").strip()
    if value:
        return value
    base = (os.environ.get("PAY_NOTIFY_BASE_URL") or "").strip().rstrip("/")
    if not base:
        raise PaymentChannelNotConfigured("未配置通知地址：请在支付配置中填写 notify_url 或设置 PAY_NOTIFY_BASE_URL")
    return f"{base}/api/payments/notify/wechat"


class WechatPayAdapter(PaymentGatewayProtocol):
    provider = "wechat"

    def _require(self, *keys: str) -> dict:
        missing = [key for key in keys if not (self.config.get(key) or "").strip()]
        if missing:
            raise PaymentChannelNotConfigured(f"微信支付渠道未完成配置，缺少字段: {', '.join(missing)}")
        return self.config

    def create_payment(self, order, *, channel: str = "web") -> dict:
        """创建支付。`channel='h5'` 走 H5 支付，其余走 Native 扫码。

        - Native 返回 `code_url`（二维码内容）：PC 直接扫码；手机上可
          **保存到相册**后用微信「扫一扫 → 从相册选取」或**长按识别**，
          同样能付款。
        - H5 返回 `h5_url`：手机上点一下直接唤起微信 App 支付，付完跳回。

        两者都能在手机上用，选 H5 是为了「少一步」，不是 Native 不可用。
        前端把 `code_url` 与 `pay_url` 都渲染成二维码 + 跳转按钮两种入口。

        H5 支付要求请求带客户端 IP（`scene_info.payer_client_ip`），
        微信用它做风控；拿不到真实 IP 时用 `0.0.0.0` 会被拒绝，
        因此调用方应尽量传 `client_ip`（OrderService 已记录下单 IP）。
        """
        config = self._require("app_id", "mch_id", "serial_no", "private_key", "api_v3_key")
        is_h5 = str(channel or "").strip().lower() in ("h5", "mobile", "wap")
        try:
            path = (
                "/v3/pay/transactions/h5" if is_h5 else "/v3/pay/transactions/native"
            )
            body = {
                "appid": config["app_id"],
                "mchid": config["mch_id"],
                "description": self._description(order),
                "out_trade_no": order.order_no,
                "notify_url": _notify_url(config),
                "amount": {"total": int(round(float(order.amount) * 100)), "currency": "CNY"},
            }
            if is_h5:
                # 微信 H5 支付必填场景信息；payer_client_ip 用于风控。
                client_ip = self._client_ip(order)
                app_name = str(config.get("h5_app_name") or "钰见我").strip()
                body["scene_info"] = {
                    "payer_client_ip": client_ip,
                    "h5_info": {"type": "Wap", "app_name": app_name},
                }
            body_text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            headers = {
                "Authorization": _authorization("POST", path, body_text, config),
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            }
            try:
                resp = requests.post(
                    WECHAT_API_BASE + path,
                    data=body_text.encode("utf-8"),
                    headers=headers,
                    timeout=20,
                )
            except Exception as exc:
                raise FailException(f"微信支付下单失败：{exc}") from exc
            if resp.status_code != 200:
                self._raise_api_error(resp)
            data = resp.json()
        except PaymentChannelNotConfigured:
            raise
        except FailException:
            raise
        except Exception as exc:
            raise FailException(f"微信支付下单失败：{exc}") from exc

        if is_h5:
            h5_url = data.get("h5_url") or ""
            if not h5_url:
                raise FailException("微信 H5 下单失败：未返回支付地址")
            return {
                "provider": "wechat",
                "pay_type": "h5",
                "pay_url": h5_url,
                "out_trade_no": order.order_no,
                "amount": float(order.amount),
            }

        code_url = data.get("code_url") or ""
        if not code_url:
            raise FailException("微信支付下单失败：未返回二维码")
        return {
            "provider": "wechat",
            "pay_type": "native",
            "code_url": code_url,
            "out_trade_no": order.order_no,
            "amount": float(order.amount),
        }

    @staticmethod
    def _client_ip(order) -> str:
        """取下单客户端 IP（微信 H5 风控必填）。

        `PurchaseOrder.client_ip` 由 OrderService 在下单时写入；
        缺失或非法时用 `127.0.0.1`（微信在测试商户下接受，生产应保证真实 IP）。
        """
        raw = str(getattr(order, "client_ip", "") or "").strip()
        # 取 X-Forwarded-For 的第一段
        if "," in raw:
            raw = raw.split(",", 1)[0].strip()
        if not raw or raw in ("localhost", "::1"):
            return "127.0.0.1"
        return raw

    def verify_callback(self, payload, headers: dict | None = None) -> dict:
        config = self._require("api_v3_key")
        body = payload if isinstance(payload, (bytes, bytearray)) else str(payload).encode("utf-8")
        headers = headers or {}
        body_text = body.decode("utf-8")
        if config.get("platform_public_key"):
            timestamp = headers.get("Wechatpay-Timestamp") or headers.get("wechatpay-timestamp") or ""
            nonce = headers.get("Wechatpay-Nonce") or headers.get("wechatpay-nonce") or ""
            signature = headers.get("Wechatpay-Signature") or headers.get("wechatpay-signature") or ""
            canonical = f"{timestamp}\n{nonce}\n{body_text}\n"
            if not rsa_verify(config["platform_public_key"], canonical, signature):
                raise FailException("微信支付回调验签失败")
        try:
            envelope = json.loads(body_text)
            resource = envelope["resource"]
            data = _decrypt_resource(
                resource.get("ciphertext") or "",
                resource.get("nonce") or "",
                resource.get("associated_data") or "",
                config["api_v3_key"],
            )
        except Exception as exc:
            raise FailException("微信支付回调数据解密失败") from exc
        return {
            "order_no": data.get("out_trade_no") or "",
            "transaction_id": data.get("transaction_id") or "",
            "paid": (data.get("trade_state") or "") == "SUCCESS",
            "amount_fen": int((data.get("amount") or {}).get("total") or 0),
        }

    def query_status(self, order_no: str) -> dict:
        config = self._require("app_id", "mch_id", "serial_no", "private_key")
        path = f"/v3/pay/transactions/out-trade-no/{quote(order_no)}?mchid={config['mch_id']}"
        headers = {
            "Authorization": _authorization("GET", path, "", config),
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        try:
            resp = requests.get(WECHAT_API_BASE + path, headers=headers, timeout=20)
        except Exception as exc:
            raise FailException(f"微信支付订单查询失败：{exc}") from exc
        if resp.status_code != 200:
            self._raise_api_error(resp)
        data = resp.json()
        return {
            "order_no": order_no,
            "status": data.get("trade_state") or "unknown",
            "transaction_id": data.get("transaction_id"),
        }

    def refund(self, order, *, amount: float, refund_no: str, reason: str = "") -> dict:
        """微信支付 V3 原路退款。

        `POST /v3/refund/domestic/refunds`：支持部分退款，`amount.refund` 为本次退款分，
        `amount.total` 为原订单总额分；`out_refund_no` 为商户退款单号（幂等键）。
        """
        config = self._require("app_id", "mch_id", "serial_no", "private_key")
        path = "/v3/refund/domestic/refunds"
        refund_fen = int(round(float(amount) * 100))
        total_fen = int(round(float(order.amount) * 100))
        if refund_fen <= 0 or refund_fen > total_fen:
            raise PaymentRefundError("微信退款金额无效")
        try:
            body = {
                "out_trade_no": order.order_no,
                "out_refund_no": refund_no,
                "reason": (reason or "用户售后退款")[:80],
                "amount": {"refund": refund_fen, "total": total_fen, "currency": "CNY"},
            }
            body_text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            headers = {
                "Authorization": _authorization("POST", path, body_text, config),
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            }
            resp = requests.post(
                WECHAT_API_BASE + path,
                data=body_text.encode("utf-8"),
                headers=headers,
                timeout=20,
            )
        except PaymentChannelNotConfigured:
            raise
        except Exception as exc:
            raise PaymentRefundError(f"微信退款请求失败：{exc}") from exc
        if resp.status_code not in (200, 201):
            try:
                detail = resp.json()
                message = detail.get("message") or detail.get("code") or ""
            except Exception:
                message = resp.text[:200]
            raise PaymentRefundError(f"微信退款失败({resp.status_code})：{message}".strip())
        try:
            data = resp.json() or {}
        except Exception as exc:
            raise PaymentRefundError("微信退款响应格式错误") from exc
        return {
            "refund_id": data.get("refund_id") or "",
            "status": str(data.get("status") or "UNKNOWN").upper(),
            "refund_no": data.get("out_refund_no") or refund_no,
        }

    @staticmethod
    def _description(order) -> str:
        plan_type = (order.plan_type or "").strip()
        if plan_type == "membership":
            return "会员套餐购买"
        if plan_type == "credits":
            return "算力包购买"
        if plan_type == "balance":
            return "余额充值"
        if plan_type == "storage_addon":
            return "存储扩容包购买"
        return "订单支付"

    @staticmethod
    def _raise_api_error(resp) -> None:
        try:
            detail = resp.json()
            code = detail.get("code") or ""
            message = detail.get("message") or ""
        except Exception:
            code, message = "", resp.text[:200]
        raise FailException(f"微信支付接口错误({resp.status_code}) {code} {message}".strip())