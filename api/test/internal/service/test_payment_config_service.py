from types import SimpleNamespace

from internal.service import tool_credential_encryptor as enc
from internal.service.payment_config_service import (
    DEFAULT_PROVIDER_NAMES,
    PaymentConfigService,
)


class _QueryStub:
    def __init__(self, *, all_result=None, one_or_none_result=None):
        self._all_result = all_result or []
        self._one_or_none_result = one_or_none_result
        self.filters = []

    def filter(self, *args, **kwargs):
        self.filters.append((args, kwargs))
        return self

    def order_by(self, *args, **kwargs):
        return self

    def all(self):
        return self._all_result

    def one_or_none(self):
        return self._one_or_none_result


class _SessionStub:
    def __init__(self, query_result):
        self._query_result = query_result

    def query(self, *_args, **_kwargs):
        return self._query_result


def _config(provider, *, name="", enabled=False):
    return SimpleNamespace(provider=provider, name=name, enabled=enabled, configs={})


def test_list_enabled_providers_returns_only_enabled_in_supported_order():
    rows = [
        _config("alipay", name="支付宝", enabled=True),
        _config("wechat", name="微信支付", enabled=True),
    ]
    svc = PaymentConfigService(session=_SessionStub(_QueryStub(all_result=rows)))
    result = svc.list_enabled_providers()
    # SUPPORTED_PROVIDERS 顺序固定为 wechat → alipay
    assert [item["provider"] for item in result] == ["wechat", "alipay"]
    assert result[0]["name"] == "微信支付"
    assert result[1]["name"] == "支付宝"


def test_list_enabled_providers_excludes_disabled_channels():
    rows = [
        _config("wechat", name="微信支付", enabled=False),
        _config("alipay", name="支付宝", enabled=False),
    ]
    svc = PaymentConfigService(session=_SessionStub(_QueryStub(all_result=rows)))
    assert svc.list_enabled_providers() == []


def test_list_enabled_providers_falls_back_to_default_name():
    rows = [_config("wechat", name="", enabled=True)]
    svc = PaymentConfigService(session=_SessionStub(_QueryStub(all_result=rows)))
    result = svc.list_enabled_providers()
    assert result == [{"provider": "wechat", "name": DEFAULT_PROVIDER_NAMES["wechat"]}]


def test_list_enabled_providers_hides_unknown_provider():
    rows = [_config("paypal", name="PayPal", enabled=True)]
    svc = PaymentConfigService(session=_SessionStub(_QueryStub(all_result=rows)))
    assert svc.list_enabled_providers() == []


def _svc():
    return PaymentConfigService(session=_SessionStub(_QueryStub()))


def test_sanitize_masks_long_secrets_with_fixed_sentinel():
    """1703 字符应用私钥/450 字符公钥的掩码长度必须固定，不泄露原文长度。"""
    private_key = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQ" * 48
    public_key = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA" * 10
    assert len(private_key) > 1600
    config = SimpleNamespace(
        provider="alipay",
        name="支付宝",
        enabled=True,
        configs={
            "private_key": enc.encrypt_value(private_key),
            "ali_public_key": enc.encrypt_value(public_key),
            "app_id": "2021000000000000",
        },
        updated_at=None,
    )

    masked = _svc()._sanitize(config)["configs"]

    assert masked["private_key"] == enc.MASK_SENTINEL
    assert masked["ali_public_key"] == enc.MASK_SENTINEL
    assert len(masked["private_key"]) == len(masked["ali_public_key"]) == 6
    # 明文展示字段不受影响
    assert masked["app_id"] == "2021000000000000"


def test_encrypt_payload_treats_mask_as_unchanged_and_keeps_missing_keys():
    existing_cipher = enc.encrypt_value("real-private-key")
    existing = {"private_key": existing_cipher, "app_id": "old-app-id"}

    encrypted = _svc()._encrypt_payload(
        {"private_key": enc.MASK_SENTINEL}, existing_configs=existing
    )

    # 掩码回填不得把 "******" 当真实凭证加密
    assert encrypted["private_key"] == existing_cipher
    assert enc.decrypt_value(encrypted["private_key"]) == "real-private-key"
    # 未提交的字段沿用既有值（编辑单个字段不会清空其他密钥）
    assert encrypted["app_id"] == "old-app-id"


def test_encrypt_payload_encrypts_real_new_value_and_allows_explicit_clear():
    existing = {"private_key": enc.encrypt_value("old-key")}

    encrypted = _svc()._encrypt_payload(
        {"private_key": "new-real-key"}, existing_configs=existing
    )
    assert enc.decrypt_value(encrypted["private_key"]) == "new-real-key"

    cleared = _svc()._encrypt_payload({"private_key": ""}, existing_configs=existing)
    assert cleared["private_key"] == ""
