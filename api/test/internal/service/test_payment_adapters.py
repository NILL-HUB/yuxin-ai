"""支付适配器单元测试：RSA 签名/验签、微信回调解密验签、支付宝下单/验签。"""
import base64
import json

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding
from cryptography.hazmat.primitives.asymmetric import rsa


def _gen_keypair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return private_pem, public_pem


MERCHANT_PRIVATE, MERCHANT_PUBLIC = _gen_keypair()
PLATFORM_PRIVATE, PLATFORM_PUBLIC = _gen_keypair()


class _OrderStub:
    def __init__(self, order_no="PO202601010001", amount="60.00", plan_type="credits"):
        self.order_no = order_no
        self.amount = amount
        self.plan_type = plan_type


class TestWechatPay:
    def make_config(self):
        return {
            "app_id": "wx-test-appid",
            "mch_id": "1900000109",
            "serial_no": "ABC1234567",
            "private_key": MERCHANT_PRIVATE,
            "api_v3_key": "0123456789abcdef0123456789abcdef",
            "platform_public_key": PLATFORM_PUBLIC,
            "notify_url": "https://example.com/api/payments/notify/wechat",
        }

    def test_rsa_sign_verify_roundtrip(self):
        from internal.service.payment.wechat_pay import rsa_sign, rsa_verify

        message = "POST\n/v3/pay/transactions/native\n1680000000\ntest\n{}\n"
        signature = rsa_sign(MERCHANT_PRIVATE, message)
        assert rsa_verify(MERCHANT_PUBLIC, message, signature) is True
        assert rsa_verify(MERCHANT_PUBLIC, message + "tampered", signature) is False

    def test_missing_config_raises(self):
        from internal.exception import FailException
        from internal.service.payment.gateway_base import PaymentChannelNotConfigured
        from internal.service.payment.wechat_pay import WechatPayAdapter

        adapter = WechatPayAdapter({})
        with pytest.raises(PaymentChannelNotConfigured):
            adapter.create_payment(_OrderStub())

    def test_create_payment_requires_channel_config(self):
        from internal.service.payment.wechat_pay import WechatPayAdapter

        adapter = WechatPayAdapter(self.make_config())
        with pytest.raises(Exception):
            # 无网络环境下会请求微信 API 失败，但必须先通过配置校验
            adapter.create_payment(_OrderStub())

    def test_verify_callback_decrypt_and_verify(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        from internal.service.payment.wechat_pay import WechatPayAdapter

        config = self.make_config()
        resource = {
            "mchid": config["mch_id"],
            "out_trade_no": _OrderStub().order_no,
            "transaction_id": "420000123420250101000000",
            "trade_state": "SUCCESS",
            "amount": {"total": 6000, "payer_total": 6000, "currency": "CNY", "payer_currency": "CNY"},
        }
        nonce_bytes = b"abcdefghijkl"
        aesgcm = AESGCM(config["api_v3_key"].encode("utf-8"))
        ciphertext = aesgcm.encrypt(
            nonce_bytes, json.dumps(resource).encode("utf-8"), b"transaction"
        )
        body = json.dumps({
            "id": "evt-test",
            "event_type": "TRANSACTION.SUCCESS",
            "resource_type": "encrypt-resource",
            "resource": {
                "algorithm": "AEAD_AES_256_GCM",
                "ciphertext": base64.b64encode(ciphertext).decode("utf-8"),
                "nonce": base64.b64encode(nonce_bytes).decode("utf-8"),
                "associated_data": "transaction",
            },
        }).encode("utf-8")
        timestamp = "1680000000"
        callback_nonce = "callnonce123"
        canonical = f"{timestamp}\n{callback_nonce}\n{body.decode('utf-8')}\n"
        plat_key = serialization.load_pem_private_key(PLATFORM_PRIVATE.encode("utf-8"), password=None)
        signature = base64.b64encode(
            plat_key.sign(canonical.encode("utf-8"), rsa_padding.PKCS1v15(), hashes.SHA256())
        ).decode("utf-8")
        headers = {
            "Wechatpay-Timestamp": timestamp,
            "Wechatpay-Nonce": callback_nonce,
            "Wechatpay-Signature": signature,
            "Wechatpay-Serial": "PLATFORM-SERIAL",
        }
        result = WechatPayAdapter(config).verify_callback(body, headers)
        assert result["order_no"] == _OrderStub().order_no
        assert result["transaction_id"] == resource["transaction_id"]
        assert result["paid"] is True
        assert result["amount_fen"] == 6000

    def test_verify_callback_tampered_body_rejected(self):
        from internal.service.payment.wechat_pay import WechatPayAdapter

        config = self.make_config()
        body = json.dumps({"event_type": "TRANSACTION.SUCCESS"}).encode("utf-8")
        headers = {
            "Wechatpay-Timestamp": "1680000000",
            "Wechatpay-Nonce": "n",
            "Wechatpay-Signature": "bad",
        }
        with pytest.raises(Exception):
            WechatPayAdapter(config).verify_callback(body, headers)


class TestAlipay:
    def make_config(self):
        return {
            "app_id": "2021003122699999",
            "private_key": MERCHANT_PRIVATE,
            "ali_public_key": MERCHANT_PUBLIC,
            "notify_url": "https://example.com/api/payments/notify/alipay",
            "return_url": "https://example.com/membership",
        }

    def test_create_payment_builds_signed_url(self):
        from internal.service.payment.alipay import AlipayAdapter

        params = AlipayAdapter(self.make_config()).create_payment(_OrderStub())
        assert params["provider"] == "alipay"
        assert params["pay_type"] == "page"
        assert "gateway.do" in params["pay_url"]
        assert "PO202601010001" in params["pay_url"]
        assert "sign=" in params["pay_url"]
        assert params["amount"] == 60.0

    def test_verify_callback_signed_payload(self):
        from internal.service.payment.alipay import AlipayAdapter, rsa2_sign, _sign_str

        config = self.make_config()
        payload = {
            "app_id": config["app_id"],
            "charset": "utf-8",
            "sign_type": "RSA2",
            "out_trade_no": "PO202601010001",
            "trade_no": "2026010122001400000500000000",
            "trade_status": "TRADE_SUCCESS",
            "total_amount": "60.00",
            "seller_id": "2088102146225135",
        }
        sign = rsa2_sign(config["private_key"], _sign_str(payload))
        payload["sign"] = sign
        result = AlipayAdapter(config).verify_callback(payload)
        assert result["order_no"] == "PO202601010001"
        assert result["transaction_id"] == payload["trade_no"]
        assert result["paid"] is True
        assert result["amount"] == 60.0

    def test_verify_callback_rejects_bad_sign(self):
        from internal.service.payment.alipay import AlipayAdapter

        config = self.make_config()
        payload = {
            "app_id": config["app_id"],
            "out_trade_no": "PO202601010001",
            "trade_status": "TRADE_SUCCESS",
            "total_amount": "60.00",
            "sign": "invalid-signature",
        }
        with pytest.raises(Exception):
            AlipayAdapter(config).verify_callback(payload)


class TestNormalization:
    def test_normalize_provider_alias(self):
        from internal.service.payment.gateway_base import normalize_provider

        assert normalize_provider("wechatpay") == "wechat"
        assert normalize_provider("wechat") == "wechat"
        assert normalize_provider("alipay") == "alipay"
        assert normalize_provider("ALIPAY ") == "alipay"

    def test_get_adapter_registry(self):
        from internal.service.payment.gateway_base import get_payment_adapter

        assert get_payment_adapter("wechat").provider == "wechat"
        assert get_payment_adapter("wechatpay").provider == "wechat"
        assert get_payment_adapter("alipay").provider == "alipay"

# ---------------------------------------------------------------------------
# 支付形态选择（2026-12-04 打通 Web 支付链路）
# ---------------------------------------------------------------------------
#
# 背景：此前只实现了「桌面形态」（支付宝 page / 微信 native）。手机浏览器里
# 支付宝 page 会提示「请在电脑上打开」、微信 native 返回的二维码没法「扫自己
# 屏幕」，等于移动端完全付不了款。现在按 client_channel 选形态：
#   - web → 支付宝 page.pay / 微信 native（扫码）
#   - h5  → 支付宝 wap.pay  / 微信 h5（返回 h5_url，可唤起 App）


class TestAlipayChannelForms:
    def make_config(self):
        return {
            "app_id": "2021003122699999",
            "private_key": MERCHANT_PRIVATE,
            "ali_public_key": MERCHANT_PUBLIC,
            "notify_url": "https://example.com/api/payments/notify/alipay",
            "return_url": "https://example.com/membership",
        }

    def test_web_uses_page_pay(self):
        from internal.service.payment.alipay import AlipayAdapter

        params = AlipayAdapter(self.make_config()).create_payment(_OrderStub(), channel="web")
        assert params["pay_type"] == "page"
        assert "alipay.trade.page.pay" in params["pay_url"]

    def test_h5_uses_wap_pay(self):
        """手机浏览器必须走 wap.pay：page.pay 在手机上会提示去电脑打开。"""
        from internal.service.payment.alipay import AlipayAdapter

        params = AlipayAdapter(self.make_config()).create_payment(_OrderStub(), channel="h5")
        assert params["pay_type"] == "h5"
        assert "alipay.trade.wap.pay" in params["pay_url"]

    def test_h5_carries_quit_url(self):
        """wap 形态要带 quit_url：用户在支付宝页点返回能回到收银台。"""
        import urllib.parse

        from internal.service.payment.alipay import AlipayAdapter

        params = AlipayAdapter(self.make_config()).create_payment(_OrderStub(), channel="h5")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(params["pay_url"]).query)
        biz = json.loads(query["biz_content"][0])
        assert biz["product_code"] == "QUICK_WAP_WAY"
        assert biz["quit_url"] == "https://example.com/membership"

    def test_page_does_not_use_quick_wap_way(self):
        import urllib.parse

        from internal.service.payment.alipay import AlipayAdapter

        params = AlipayAdapter(self.make_config()).create_payment(_OrderStub(), channel="web")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(params["pay_url"]).query)
        biz = json.loads(query["biz_content"][0])
        assert biz["product_code"] == "FAST_INSTANT_TRADE_PAY"
        assert "quit_url" not in biz

    def test_page_and_wap_both_carry_notify_and_return_url(self):
        import urllib.parse

        from internal.service.payment.alipay import AlipayAdapter

        adapter = AlipayAdapter(self.make_config())
        for channel in ("web", "h5"):
            params = adapter.create_payment(_OrderStub(), channel=channel)
            query = urllib.parse.parse_qs(urllib.parse.urlparse(params["pay_url"]).query)
            assert query["notify_url"][0] == "https://example.com/api/payments/notify/alipay"
            assert query["return_url"][0] == "https://example.com/membership"


class TestWechatChannelForms:
    def make_config(self):
        return {
            "app_id": "wx-test-appid",
            "mch_id": "1900000109",
            "serial_no": "5157F09EFDC096DE15EBE81A47057A7232F1B8E1",
            "private_key": MERCHANT_PRIVATE,
            "api_v3_key": "a" * 32,
            "notify_url": "https://example.com/api/payments/notify/wechat",
        }

    class _Resp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def _patch_post(self, monkeypatch, payload):
        import internal.service.payment.wechat_pay as wx

        captured = {}

        def _post(url, data=None, headers=None, timeout=None):
            captured["url"] = url
            captured["body"] = json.loads((data or b"{}").decode("utf-8"))
            return self._Resp(payload)

        monkeypatch.setattr(wx.requests, "post", _post)
        return captured

    def test_web_uses_native_qrcode(self, monkeypatch):
        from internal.service.payment.wechat_pay import WechatPayAdapter

        captured = self._patch_post(monkeypatch, {"code_url": "weixin://wxpay/bizpayurl?pr=abc"})

        params = WechatPayAdapter(self.make_config()).create_payment(_OrderStub(), channel="web")

        assert captured["url"].endswith("/v3/pay/transactions/native")
        assert params["pay_type"] == "native"
        assert params["code_url"].startswith("weixin://")
        assert "scene_info" not in captured["body"]

    def test_h5_uses_h5_endpoint_and_returns_url(self, monkeypatch):
        """手机端必须走 H5：native 的二维码内容没法「扫自己屏幕」。"""
        from internal.service.payment.wechat_pay import WechatPayAdapter

        captured = self._patch_post(
            monkeypatch, {"h5_url": "https://wx.tenpay.com/cgi-bin/mmpayweb-bin/checkmweb?prepay_id=1"}
        )

        params = WechatPayAdapter(self.make_config()).create_payment(_OrderStub(), channel="h5")

        assert captured["url"].endswith("/v3/pay/transactions/h5")
        assert params["pay_type"] == "h5"
        assert params["pay_url"].startswith("https://wx.tenpay.com/")
        # H5 必填场景信息（含客户端 IP，微信用它做风控）
        assert "scene_info" in captured["body"]
        assert captured["body"]["scene_info"]["h5_info"]["type"] == "Wap"

    def test_h5_uses_order_client_ip(self, monkeypatch):
        from internal.service.payment.wechat_pay import WechatPayAdapter

        class _OrderWithIp(_OrderStub):
            client_ip = "203.0.113.9, 10.0.0.1"

        captured = self._patch_post(monkeypatch, {"h5_url": "https://wx.tenpay.com/x"})

        WechatPayAdapter(self.make_config()).create_payment(_OrderWithIp(), channel="h5")

        # 取 X-Forwarded-For 第一段，而不是整串
        assert captured["body"]["scene_info"]["payer_client_ip"] == "203.0.113.9"

    def test_h5_missing_url_raises(self, monkeypatch):
        from internal.exception import FailException
        from internal.service.payment.wechat_pay import WechatPayAdapter

        self._patch_post(monkeypatch, {})

        with pytest.raises(FailException) as exc:
            WechatPayAdapter(self.make_config()).create_payment(_OrderStub(), channel="h5")
        assert "支付地址" in str(exc.value)
