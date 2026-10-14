"""注册强制手机号单一入口（AccountService.ensure_registration_phone_requirement）测试。"""

from types import SimpleNamespace

import pytest

from internal.exception import FailException
from internal.service.account_service import AccountService


def _service(monkeypatch, *, require_on, phone_exists=None, code_ok=True):
    monkeypatch.setattr(
        "internal.service.auth_switch_service.get_auth_switches",
        lambda session=None: {"AUTH_REQUIRE_PHONE_AT_REGISTER": require_on},
    )
    svc = AccountService.__new__(AccountService)
    svc.email_service = SimpleNamespace(
        PHONE_REGISTER_SCENE="phone_register",
        verify_code=lambda email, code, scene=None, contact=None: code_ok and code == "8888",
    )
    svc.get_account_by_phone = lambda phone: phone_exists
    return svc


def test_disabled_is_noop(monkeypatch):
    svc = _service(monkeypatch, require_on=False)
    assert svc.ensure_registration_phone_requirement("", "") == ""


def test_requires_valid_phone(monkeypatch):
    svc = _service(monkeypatch, require_on=True)
    with pytest.raises(FailException) as exc:
        svc.ensure_registration_phone_requirement("", "8888")
    assert exc.value.data["reason_code"] == "PHONE_REQUIRED"

    with pytest.raises(FailException) as exc:
        svc.ensure_registration_phone_requirement("123", "8888")
    assert exc.value.data["reason_code"] == "PHONE_REQUIRED"


def test_rejects_taken_phone(monkeypatch):
    svc = _service(monkeypatch, require_on=True, phone_exists=object())
    with pytest.raises(FailException) as exc:
        svc.ensure_registration_phone_requirement("13800000000", "8888")
    assert exc.value.data["reason_code"] == "PHONE_TAKEN"


def test_requires_phone_code(monkeypatch):
    svc = _service(monkeypatch, require_on=True)
    with pytest.raises(FailException) as exc:
        svc.ensure_registration_phone_requirement("13800000000", "")
    assert exc.value.data["reason_code"] == "PHONE_CODE_REQUIRED"


def test_rejects_wrong_code(monkeypatch):
    svc = _service(monkeypatch, require_on=True, code_ok=False)
    with pytest.raises(FailException, match="验证码错误或已过期"):
        svc.ensure_registration_phone_requirement("13800000000", "0000")


def test_returns_normalized_phone_on_success(monkeypatch):
    svc = _service(monkeypatch, require_on=True)
    result = svc.ensure_registration_phone_requirement("13800000000", "8888")
    assert result == svc.normalize_phone("13800000000")
