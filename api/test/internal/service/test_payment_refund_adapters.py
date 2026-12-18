import json
import types

import pytest

from internal.exception import FailException
from internal.service.payment import alipay, wechat_pay
from internal.service.payment.protocol import PaymentChannelNotConfigured, PaymentRefundError
from internal.service.payment.alipay import AlipayAdapter
from internal.service.payment.wechat_pay import WechatPayAdapter


def _order(plan_type="membership", order_no="PO202612190001", amount="100.00"):
    return types.SimpleNamespace(order_no=order_no, amount=amount, plan_type=plan_type, client_ip="127.0.0.1")


class _Response:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or json.dumps(self._payload)

    def json(self):
        return self._payload


WECHAT_CONFIG = {
    "app_id": "wx-app",
    "mch_id": "1900000001",
    "serial_no": "SERIAL",
    "private_key": "PRIVATE",
    "api_v3_key": "v3key",
}


class TestWechatRefund:
    def test_refund_posts_domestic_refund_request(self, monkeypatch):
        captured = {}

        def _post(url, data=None, headers=None, timeout=None):
            captured["url"] = url
            captured["body"] = json.loads(data.decode("utf-8"))
            captured["headers"] = headers
            return _Response(200, {"refund_id": "50000000382019052709732678859", "status": "SUCCESS", "out_refund_no": "RFPO202612190001"})

        monkeypatch.setattr(wechat_pay, "_authorization", lambda method, path, body, config: f"AUTH {method} {path}")
        monkeypatch.setattr(wechat_pay.requests, "post", _post)
        adapter = WechatPayAdapter(WECHAT_CONFIG)

        result = adapter.refund(_order(), amount=95.0, refund_no="RFPO202612190001", reason="用户售后退款")

        assert captured["url"].endswith("/v3/refund/domestic/refunds")
        assert captured["headers"]["Authorization"] == "AUTH POST /v3/refund/domestic/refunds"
        assert captured["body"]["out_trade_no"] == "PO202612190001"
        assert captured["body"]["out_refund_no"] == "RFPO202612190001"
        assert captured["body"]["amount"] == {"refund": 9500, "total": 10000, "currency": "CNY"}
        assert result["refund_id"] == "50000000382019052709732678859"
        assert result["status"] == "SUCCESS"

    def test_refund_raises_refund_error_on_api_failure(self, monkeypatch):
        monkeypatch.setattr(wechat_pay, "_authorization", lambda *args, **kwargs: "AUTH")
        monkeypatch.setattr(wechat_pay.requests, "post", lambda *args, **kwargs: _Response(400, {"code": "NOT_ENOUGH", "message": "基本账户余额不足"}))
        adapter = WechatPayAdapter(WECHAT_CONFIG)

        with pytest.raises(PaymentRefundError, match="基本账户余额不足"):
            adapter.refund(_order(), amount=100.0, refund_no="RF1")

    def test_refund_requires_channel_config(self):
        adapter = WechatPayAdapter({"app_id": "wx-app"})
        with pytest.raises(PaymentChannelNotConfigured, match="缺少字段"):
            adapter.refund(_order(), amount=100.0, refund_no="RF1")

    def test_refund_rejects_invalid_amount(self):
        adapter = WechatPayAdapter(WECHAT_CONFIG)
        with pytest.raises(PaymentRefundError, match="金额无效"):
            adapter.refund(_order(), amount=0, refund_no="RF1")
        with pytest.raises(PaymentRefundError, match="金额无效"):
            adapter.refund(_order(amount="100.00"), amount=120.0, refund_no="RF1")

    def test_description_supports_storage_addon(self):
        assert WechatPayAdapter._description(_order(plan_type="storage_addon")) == "存储扩容包购买"


ALIPAY_CONFIG = {"app_id": "ali-app", "private_key": "PRIVATE", "ali_public_key": "PUBLIC"}


class TestAlipayRefund:
    def test_refund_posts_trade_refund_request(self, monkeypatch):
        captured = {}

        def _post(url, data=None, timeout=None):
            captured["url"] = url
            captured["data"] = data
            return _Response(200, {"alipay_trade_refund_response": {"code": "10000", "trade_no": "2013112011001004330000121536", "fund_change": "Y"}})

        monkeypatch.setattr(alipay, "rsa2_sign", lambda key, content: "SIGN")
        monkeypatch.setattr(alipay.requests, "post", _post)
        adapter = AlipayAdapter(ALIPAY_CONFIG)

        result = adapter.refund(_order(), amount=95.0, refund_no="RFPO202612190001", reason="用户售后退款")

        assert captured["url"].endswith("/gateway.do")
        assert captured["data"]["method"] == "alipay.trade.refund"
        assert captured["data"]["sign"] == "SIGN"
        biz = json.loads(captured["data"]["biz_content"])
        assert biz["out_trade_no"] == "PO202612190001"
        assert biz["refund_amount"] == "95.00"
        assert biz["out_request_no"] == "RFPO202612190001"
        assert result["refund_id"] == "2013112011001004330000121536"
        assert result["status"] == "SUCCESS"

    def test_refund_raises_refund_error_on_business_failure(self, monkeypatch):
        monkeypatch.setattr(alipay, "rsa2_sign", lambda *args, **kwargs: "SIGN")
        monkeypatch.setattr(
            alipay.requests,
            "post",
            lambda *args, **kwargs: _Response(200, {"alipay_trade_refund_response": {"code": "40004", "msg": "Business Failed", "sub_msg": "交易退款失败"}}),
        )
        adapter = AlipayAdapter(ALIPAY_CONFIG)

        with pytest.raises(PaymentRefundError, match="交易退款失败"):
            adapter.refund(_order(), amount=100.0, refund_no="RF1")

    def test_refund_requires_channel_config(self):
        adapter = AlipayAdapter({"app_id": "ali-app"})
        with pytest.raises(PaymentChannelNotConfigured, match="缺少字段"):
            adapter.refund(_order(), amount=100.0, refund_no="RF1")

    def test_description_supports_storage_addon(self):
        assert AlipayAdapter._description(_order(plan_type="storage_addon")) == "存储扩容包购买"
