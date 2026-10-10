"""provider extra_headers 归一化测试（provider 级自定义请求头的 admin 入口）。"""
import pytest

from internal.exception import ValidateErrorException
from internal.service.admin_model_provider_service import AdminModelProviderService


def test_normalize_extra_headers_accepts_json_string_and_dict():
    assert AdminModelProviderService._normalize_extra_headers('{"X-A": "1"}') == {"X-A": "1"}
    assert AdminModelProviderService._normalize_extra_headers({"X-A": 1}) == {"X-A": "1"}
    assert AdminModelProviderService._normalize_extra_headers(
        {"x-opencode-session": "{session_id}"}
    ) == {"x-opencode-session": "{session_id}"}


def test_normalize_extra_headers_empty_inputs():
    assert AdminModelProviderService._normalize_extra_headers("") == {}
    assert AdminModelProviderService._normalize_extra_headers(None) == {}


def test_normalize_extra_headers_rejects_invalid():
    with pytest.raises(ValidateErrorException):
        AdminModelProviderService._normalize_extra_headers("not-json")
    with pytest.raises(ValidateErrorException):
        AdminModelProviderService._normalize_extra_headers([1, 2])


def test_normalize_extra_headers_drops_blank_keys():
    assert AdminModelProviderService._normalize_extra_headers({" ": "x", "A": "b"}) == {"A": "b"}
