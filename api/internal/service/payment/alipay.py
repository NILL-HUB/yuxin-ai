"""支付宝电脑网站支付适配器（alipay.trade.page.pay）。

配置项（管理端「系统配置-支付配置」）：
  app_id              开放平台应用 ID（明文）
  private_key         应用私钥（PKCS1/PKCS8 PEM，密文保存）
  ali_public_key      支付宝公钥（PEM，密文保存）
  notify_url          异步通知地址（明文；不填则使用 PAY_NOTIFY_BASE_URL 拼接）
  return_url          同步跳转地址（明文，可选）
"""
import base64
import json
import os
import urllib.parse
from datetime import datetime

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from internal.exception import FailException
from internal.service.payment.protocol import (
    PaymentChannelNotConfigured,
    PaymentGatewayProtocol,
    PaymentRefundError,
)

ALIPAY_GATEWAY = "https://openapi.alipay.com/gateway.do"
PAID_TRADE_STATUS = ("TRADE_SUCCESS", "TRADE_FINISHED")


def _load_private_key(pem: str):
    return serialization.load_pem_private_key(pem.encode("utf-8"), password=None)


def _load_public_key(pem: str):
    return serialization.load_pem_public_key(pem.encode("utf-8"))


def rsa2_sign(private_key_pem: str, content: str) -> str:
    key = _load_private_key(private_key_pem)
    signature = key.sign(content.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(signature).decode("utf-8")


def rsa2_verify(public_key_pem: str, content: str, signature_b64: str) -> bool:
    try:
        key = _load_public_key(public_key_pem)
        key.verify(
            base64.b64decode(signature_b64),
            content.encode("utf-8"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return True
    except Exception:
        return False


def _sign_str(params: dict) -> str:
    items = sorted(
        (str(k), str(v))
        for k, v in params.items()
        if k not in ("sign", "sign_type") and v is not None and str(v) != ""
    )
    return "&".join(f"{k}={v}" for k, v in items)


def _notify_url(config: dict) -> str:
    value = (config.get("notify_url") or "").strip()
    if value:
        return value
    base = (os.environ.get("PAY_NOTIFY_BASE_URL") or "").strip().rstrip("/")
    if not base:
        raise PaymentChannelNotConfigured("未配置通知地址：请在支付配置中填写 notify_url 或设置 PAY_NOTIFY_BASE_URL")
    return f"{base}/api/payments/notify/alipay"


class AlipayAdapter(PaymentGatewayProtocol):
    provider = "alipay"

    def _require(self, *keys: str) -> dict:
        missing = [key for key in keys if not (self.config.get(key) or "").strip()]
        if missing:
            raise PaymentChannelNotConfigured(f"支付宝渠道未完成配置，缺少字段: {', '.join(missing)}")
        return self.config

    def _common_params(self, method: str, biz_content: dict) -> dict:
        config = self._require("app_id", "private_key", "ali_public_key")
        params = {
            "app_id": config["app_id"],
            "method": method,
            "format": "JSON",
            "charset": "utf-8",
            "sign_type": "RSA2",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "version": "1.0",
            "biz_content": json.dumps(biz_content, ensure_ascii=False, separators=(",", ":")),
        }
        # 两类「跳转支付」都要带 notify_url/return_url；query 只需 notify_url。
        if method in ("alipay.trade.page.pay", "alipay.trade.wap.pay"):
            notify = (config.get("notify_url") or "").strip()
            if notify:
                params["notify_url"] = notify
            ret = (config.get("return_url") or "").strip()
            if ret:
                params["return_url"] = ret
        elif method == "alipay.trade.query":
            notify = (config.get("notify_url") or "").strip()
            if notify:
                params["notify_url"] = notify
        return params

    def create_payment(self, order, *, channel: str = "web") -> dict:
        """创建支付。`channel` 决定用哪个形态：

        - `web`（桌面浏览器）：`alipay.trade.page.pay`（电脑网站支付）
        - `h5`（手机浏览器/App 内系统浏览器）：`alipay.trade.wap.pay`（手机网站支付）

        page.pay 在手机浏览器上体验差（提示「请在电脑上打开」），所以手机端
        优先 wap；但两者返回的 `pay_url` 都是普通 URL，都能渲染成二维码供
        支付宝 App 扫一扫/长按识别，因此 `pay_type` 不是「唯一用法」。
        """
        config = self._require("app_id", "private_key", "ali_public_key")
        is_h5 = str(channel or "").strip().lower() in ("h5", "mobile", "wap")
        method = "alipay.trade.wap.pay" if is_h5 else "alipay.trade.page.pay"
        try:
            biz_content = {
                "out_trade_no": order.order_no,
                "total_amount": f"{float(order.amount):.2f}",
                "subject": self._description(order),
                "product_code": "QUICK_WAP_WAY" if is_h5 else "FAST_INSTANT_TRADE_PAY",
            }
            if is_h5:
                # quit_url：用户在支付宝页点「返回」时回到我们的收银台
                ret = (config.get("return_url") or "").strip()
                if ret:
                    biz_content["quit_url"] = ret
            params = self._common_params(method, biz_content)
            params["sign"] = rsa2_sign(config["private_key"], _sign_str(params))
            pay_url = ALIPAY_GATEWAY + "?" + urllib.parse.urlencode(params)
        except PaymentChannelNotConfigured:
            raise
        except Exception as exc:
            raise FailException(f"支付宝下单失败：{exc}") from exc
        return {
            "provider": "alipay",
            "pay_type": "h5" if is_h5 else "page",
            "pay_url": pay_url,
            "out_trade_no": order.order_no,
            "amount": float(order.amount),
        }

    def verify_callback(self, payload, headers: dict | None = None) -> dict:
        config = self._require("ali_public_key")
        params = dict(payload or {})
        sign = params.pop("sign", "") or ""
        params.pop("sign_type", None)
        if not sign or not rsa2_verify(config["ali_public_key"], _sign_str(params), sign):
            raise FailException("支付宝回调验签失败")
        status = params.get("trade_status") or ""
        return {
            "order_no": params.get("out_trade_no") or "",
            "transaction_id": params.get("trade_no") or "",
            "paid": status in PAID_TRADE_STATUS,
            "amount": float(params.get("total_amount") or 0),
        }

    def query_status(self, order_no: str) -> dict:
        config = self._require("app_id", "private_key", "ali_public_key")
        params = self._common_params("alipay.trade.query", {"out_trade_no": order_no})
        params["sign"] = rsa2_sign(config["private_key"], _sign_str(params))
        try:
            resp = requests.post(ALIPAY_GATEWAY, data=params, timeout=20)
        except Exception as exc:
            raise FailException(f"支付宝订单查询失败：{exc}") from exc
        try:
            data = (resp.json() or {}).get("alipay_trade_query_response") or {}
        except Exception:
            raise FailException("支付宝订单查询响应格式错误") from None
        return {
            "order_no": order_no,
            "status": data.get("trade_status") or "unknown",
            "transaction_id": data.get("trade_no") or None,
        }

    def refund(self, order, *, amount: float, refund_no: str, reason: str = "") -> dict:
        """支付宝原路退款（alipay.trade.refund，支持部分退款）。

        必填 `out_trade_no`、`refund_amount`；`out_request_no` 为商户退款请求号（幂等键）。
        返回 `code=10000` 视为受理成功（`fund_change=Y` 表示资金已变更）。
        """
        config = self._require("app_id", "private_key", "ali_public_key")
        try:
            biz_content = {
                "out_trade_no": order.order_no,
                "refund_amount": f"{float(amount):.2f}",
                "refund_reason": (reason or "用户售后退款")[:256],
                "out_request_no": refund_no,
            }
            params = self._common_params("alipay.trade.refund", biz_content)
            params["sign"] = rsa2_sign(config["private_key"], _sign_str(params))
            resp = requests.post(ALIPAY_GATEWAY, data=params, timeout=20)
        except PaymentChannelNotConfigured:
            raise
        except Exception as exc:
            raise PaymentRefundError(f"支付宝退款请求失败：{exc}") from exc
        try:
            payload = (resp.json() or {}).get("alipay_trade_refund_response") or {}
        except Exception as exc:
            raise PaymentRefundError("支付宝退款响应格式错误") from exc
        if str(payload.get("code") or "") != "10000":
            message = payload.get("sub_msg") or payload.get("msg") or "未知错误"
            raise PaymentRefundError(f"支付宝退款失败：{message}")
        return {
            "refund_id": payload.get("trade_no") or "",
            "status": "SUCCESS" if payload.get("fund_change") == "Y" else "ACCEPTED",
            "refund_no": refund_no,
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