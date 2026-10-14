import json

import pytest

from internal.service.sms.aliyun import build_aliyun_request
from internal.service.sms.tencent import build_tencent_request


class _FakeSession:
    """内存版单行 sms_config session（id=1 惰性创建），模拟 SQLAlchemy session。"""

    def __init__(self):
        self.row = None
        self.commits = 0

    def query(self, model):
        return _FakeQuery(self)

    def add(self, row):
        if self.row is None:
            self.row = row

    def flush(self):
        pass

    def commit(self):
        self.commits += 1


class _FakeQuery:
    def __init__(self, session):
        self._session = session

    def filter(self, *args, **kwargs):
        return self

    def one_or_none(self):
        return self._session.row


class _FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _FakeResponse(self.responses.pop(0))


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _configured_service(fake_http, provider="aliyun"):
    from internal.service.sms_service import SmsService

    svc = SmsService(session=_FakeSession(), http=fake_http)
    svc.update_config(
        {
            "provider": provider,
            "access_key": "AKID",
            "access_secret": "SECRET",
            "sign_name": "平台",
            "region": "ap-guangzhou",
            "sdk_app_id": "1400000000",
            "verify_code_template": "SMS_1" if provider == "aliyun" else "123456",
        }
    )
    return svc


def test_aliyun_build_request_shape():
    req = build_aliyun_request(
        access_key="AKID",
        access_secret="SECRET",
        sign_name="平台",
        phone="13800138000",
        template_code="SMS_1",
        params={"code": "123456"},
    )
    assert req["url"] == "https://dysmsapi.aliyuncs.com/"
    assert req["body"]["PhoneNumbers"] == "13800138000"
    assert req["body"]["SignName"] == "平台"
    assert req["body"]["TemplateCode"] == "SMS_1"
    assert req["body"]["Action"] == "SendSms"
    assert req["body"]["RegionId"] == "cn-hangzhou"
    assert req["body"]["Format"] == "JSON"
    assert req["body"]["SignatureMethod"] == "HMAC-SHA1"
    assert req["body"]["SignatureVersion"] == "1.0"
    assert req["body"]["Version"] == "2017-05-25"
    assert req["body"]["AccessKeyId"] == "AKID"
    assert req["body"]["Timestamp"]
    assert req["body"]["SignatureNonce"]
    assert "Signature" in req["body"]
    assert json.loads(req["body"]["TemplateParam"]) == {"code": "123456"}


def test_aliyun_percent_encode_rfc3986():
    req = build_aliyun_request(
        access_key="AKID",
        access_secret="SECRET",
        sign_name="平台",
        phone="13800138000",
        template_code="SMS_1",
        params={"code": "123456"},
    )
    assert req["body"]["SignName"] == "平台"
    assert req["body"]["TemplateParam"] == '{"code": "123456"}'


def test_tencent_build_request_shape():
    req = build_tencent_request(
        access_key="AKID",
        access_secret="SECRET",
        region="ap-guangzhou",
        sign_name="平台",
        phone="13800138000",
        template_code="123456",
        params={"code": "123456"},
    )
    assert req["url"] == "https://sms.tencentcloudapi.com/"
    assert req["host"] if "host" in req else req["headers"]["Host"] == "sms.tencentcloudapi.com"
    assert req["headers"]["Content-Type"] == "application/json; charset=utf-8"
    assert req["headers"]["X-TC-Action"] == "SendSms"
    assert req["headers"]["X-TC-Version"] == "2021-01-11"
    assert req["headers"]["X-TC-Region"] == "ap-guangzhou"
    assert "Authorization" in req["headers"]
    assert req["headers"]["Authorization"].startswith("TC3-HMAC-SHA256 Credential=")
    assert "SignedHeaders=content-type;host;x-tc-action" in req["headers"]["Authorization"]
    assert "Signature=" in req["headers"]["Authorization"]
    assert "13800138000" in req["body"]
    assert "123456" in req["body"]
    payload = json.loads(req["body"])
    assert payload["PhoneNumberSet"] == ["13800138000"]
    assert payload["TemplateParamSet"] == ["123456"]
    assert payload["SignName"] == "平台"


def test_sms_config_update_and_get_roundtrip():
    from internal.service.sms_service import SmsService

    svc = SmsService(session=_FakeSession())
    svc.update_config(
        {
            "provider": "aliyun",
            "access_key": "AKID",
            "access_secret": "SECRET",
            "sign_name": "平台",
            "region": "cn-hangzhou",
            "sdk_app_id": "",
            "verify_code_template": "SMS_1",
        }
    )
    cfg = svc.get_config()
    assert cfg["provider"] == "aliyun"
    assert cfg["access_key"] == "AKID"
    assert cfg["sign_name"] == "平台"
    assert cfg["verify_code_template"] == "SMS_1"
    assert cfg["region"] == "cn-hangzhou"
    assert svc.is_configured() is True


def test_sms_config_update_invalid_provider():
    from internal.service.sms_service import SmsService

    svc = SmsService(session=_FakeSession())
    with pytest.raises(ValueError, match="provider 仅支持"):
        svc.update_config({"provider": "aws"})


def test_sms_config_update_provider_requires_four_fields():
    from internal.service.sms_service import SmsService

    svc = SmsService(session=_FakeSession())
    with pytest.raises(ValueError, match="开启短信需完整填写"):
        svc.update_config(
            {
                "provider": "aliyun",
                "access_key": "AKID",
                "access_secret": "",
                "sign_name": "平台",
                "verify_code_template": "SMS_1",
            }
        )


def test_sms_service_unconfigured_raises():
    from internal.service.sms_service import SmsService

    svc = SmsService(session=_FakeSession())
    assert svc.is_configured() is False
    with pytest.raises(RuntimeError, match="短信发送未配置"):
        svc.send_verification_code("13800138000", "123456")


def test_sms_service_send_verification_code_aliyun_ok():
    fake_http = _FakeHttp([{"Code": "OK", "Message": "OK"}])
    svc = _configured_service(fake_http, provider="aliyun")
    svc.send_verification_code("13800138000", "123456")
    assert len(fake_http.calls) == 1
    url, kwargs = fake_http.calls[0]
    assert url == "https://dysmsapi.aliyuncs.com/"
    assert kwargs["data"]["PhoneNumbers"] == "13800138000"
    assert json.loads(kwargs["data"]["TemplateParam"]) == {"code": "123456"}


def test_sms_service_send_aliyun_error_raises():
    fake_http = _FakeHttp([{"Code": "isv.SMS_SIGNATURE_ILLEGAL", "Message": "签名不合法"}])
    svc = _configured_service(fake_http, provider="aliyun")
    with pytest.raises(RuntimeError, match="阿里云短信失败: isv.SMS_SIGNATURE_ILLEGAL"):
        svc.send_verification_code("13800138000", "123456")


def test_sms_service_send_tencent_ok():
    fake_http = _FakeHttp([{"Response": {}}])
    svc = _configured_service(fake_http, provider="tencent")
    svc.send_verification_code("13800138000", "123456")
    assert len(fake_http.calls) == 1
    url, kwargs = fake_http.calls[0]
    assert url == "https://sms.tencentcloudapi.com/"
    assert kwargs["headers"]["X-TC-Action"] == "SendSms"
    assert "13800138000" in kwargs["content"]


def test_sms_service_send_tencent_error_raises():
    fake_http = _FakeHttp(
        [{"Response": {"Error": {"Code": "FailedOperation", "Message": "模板不匹配"}}}]
    )
    svc = _configured_service(fake_http, provider="tencent")
    with pytest.raises(RuntimeError, match="腾讯云短信失败: FailedOperation"):
        svc.send_verification_code("13800138000", "123456")


def test_sms_service_send_test_aliyun_ok():
    fake_http = _FakeHttp([{"Code": "OK"}])
    svc = _configured_service(fake_http, provider="aliyun")
    result = svc.send_test(recipient="13800138000")
    assert result["ok"] is True
    assert result["provider"] == "aliyun"
    assert result["code"] == "OK"


def test_sms_service_send_test_unconfigured_raises():
    from internal.service.sms_service import SmsService

    svc = SmsService(session=_FakeSession())
    with pytest.raises(RuntimeError, match="短信发送未配置"):
        svc.send_test(recipient="13800138000")


# ---------------------------------------------------------------------------
# 通知通道与配置安全（2026-10-14 短信审批通道）
# ---------------------------------------------------------------------------


def test_build_template_param_set_orders_numeric_keys():
    """多变量通知模板：数字键按序对应 {1}{2}；单 code 键保持旧行为。"""
    from internal.service.sms.tencent import _build_template_param_set

    assert _build_template_param_set({"2": "b", "1": "a"}) == ["a", "b"]
    assert _build_template_param_set({"code": "123456"}) == ["123456"]
    assert _build_template_param_set({}) == [""]


def test_tencent_request_uses_sdk_app_id_and_multi_vars():
    from internal.service.sms.tencent import build_tencent_request

    req = build_tencent_request(
        access_key="ak",
        access_secret="sk",
        region="ap-guangzhou",
        sign_name="钰见我",
        phone="13800000000",
        template_code="T1",
        params={"1": "摘要", "2": "abc123"},
        sdk_app_id="1400xxxx",
    )
    body = json.loads(req["body"])
    assert body["SmsSdkAppId"] == "1400xxxx"
    assert body["TemplateParamSet"] == ["摘要", "abc123"]


def test_update_config_encrypts_secrets_and_masks_on_read():
    """敏感字段落库加密、运行时解密、admin 读取掩码；callback_secret 自动生成。"""
    from internal.service.sms_service import SmsService

    session = _FakeSession()
    svc = SmsService(session=session, http=_FakeHttp([]))
    svc.update_config({
        "provider": "aliyun",
        "access_key": "AK-123456789",
        "access_secret": "SK-987654321",
        "sign_name": "钰见我",
        "verify_code_template": "T1",
    })

    stored = session.row.configs
    assert str(stored["access_key"]).startswith("gAAAAA")  # 密文落库
    assert str(stored["access_secret"]).startswith("gAAAAA")
    assert stored["callback_secret"] == ""  # 仅验证码配置不生成回调密钥（通道未就绪，2026-10-14 挂起收口）
    assert svc.get_config()["access_key"] == "AK-123456789"  # 运行时解密
    masked = svc.get_masked_config()
    assert masked["access_key"] == "******"  # 固定哨兵掩码（与 push_config 同模式）
    assert masked["callback_secret"] == stored["callback_secret"]  # 自生成路由段不掩码


def test_update_config_ignores_mask_roundtrip():
    """admin 回传掩码值时不得覆盖真实密钥。"""
    from internal.service.sms_service import SmsService

    session = _FakeSession()
    svc = SmsService(session=session, http=_FakeHttp([]))
    svc.update_config({
        "provider": "aliyun",
        "access_key": "AK-real-key",
        "access_secret": "SK-real-key",
        "sign_name": "S",
        "verify_code_template": "T",
    })
    masked = svc.get_masked_config()
    svc.update_config({"access_key": masked["access_key"]})
    assert svc.get_config()["access_key"] == "AK-real-key"


def test_update_config_requires_tencent_sdk_app_id():
    from internal.service.sms_service import SmsService

    session = _FakeSession()
    svc = SmsService(session=session, http=_FakeHttp([]))
    with pytest.raises(ValueError, match="SmsSdkAppId"):
        svc.update_config({
            "provider": "tencent",
            "access_key": "AK",
            "access_secret": "SK",
            "sign_name": "S",
            "verify_code_template": "T",
        })


def test_send_notification_requires_notification_template():
    from internal.service.sms_service import SmsService

    session = _FakeSession()
    svc = SmsService(session=session, http=_FakeHttp([]))
    svc.update_config({
        "provider": "aliyun",
        "access_key": "AK",
        "access_secret": "SK",
        "sign_name": "S",
        "verify_code_template": "T",
    })
    with pytest.raises(RuntimeError, match="notification_template_code"):
        svc.send_notification("13800000000", {"1": "x"})


def test_send_notification_uses_configured_template():
    from internal.service.sms_service import SmsService

    fake_http = _FakeHttp([{"Code": "OK"}])
    session = _FakeSession()
    svc = SmsService(session=session, http=fake_http)
    svc.update_config({
        "provider": "aliyun",
        "access_key": "AK",
        "access_secret": "SK",
        "sign_name": "S",
        "verify_code_template": "T-verify",
        "notification_template_code": "T-notify",
    })

    result = svc.send_notification("13800000000", {"1": "摘要", "2": "abc123"})

    assert result["provider"] == "aliyun"
    url, kwargs = fake_http.calls[-1]
    assert kwargs["data"]["TemplateCode"] == "T-notify"
    assert "abc123" in kwargs["data"]["TemplateParam"]


def test_is_notification_ready_requires_provider_and_notification_template():
    """审批通道就绪判据（单一权威）：provider + 通知模板；只配验证码不算就绪，
    且回调密钥也在通道就绪后才生成（「未配置即停机」）。"""
    from internal.service.sms_service import SmsService

    session = _FakeSession()
    svc = SmsService(session=session, http=_FakeHttp([]))
    assert svc.is_notification_ready() is False

    svc.update_config({
        "provider": "aliyun",
        "access_key": "AK",
        "access_secret": "SK",
        "sign_name": "S",
        "verify_code_template": "T",
    })
    assert svc.is_notification_ready() is False
    assert svc.get_config()["callback_secret"] == ""  # 仅验证码：不生成回调密钥

    svc.update_config({"notification_template_code": "T-notify"})
    assert svc.is_notification_ready() is True
    assert svc.get_config()["callback_secret"]  # 通道就绪后才生成
