from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from internal.service.global_control_config_service import GlobalControlConfigService


def _make_service(configs=None):
    service = GlobalControlConfigService.__new__(GlobalControlConfigService)
    service.session = MagicMock()
    row = SimpleNamespace(configs=configs or {})
    service._row = lambda: row
    return service, row


def test_site_filing_defaults_use_current_filing():
    service, _ = _make_service()
    cfg = service.get_config("site_filing")

    assert cfg["icp_label"] == "赣ICP备"
    assert cfg["icp_number"] == "2024039481"
    # 同主体下第 5 个网站的序号，与编号分存（展示为「…号-5」）
    assert cfg["icp_sequence"] == "-5"
    assert cfg["icp_url"] == "https://beian.miit.gov.cn"
    assert cfg["public_security_label"] == "赣公网安备"
    assert cfg["public_security_number"] == "36050202000674"


def test_site_filing_update_persists_whitelisted_fields():
    service, row = _make_service()
    updated = service.update_config(
        "site_filing",
        {
            "icp_label": "赣ICP备",
            "icp_number": "2024039481",
            "icp_url": "https://beian.miit.gov.cn",
            "unknown_field": "ignored",
        },
    )

    assert updated["icp_number"] == "2024039481"
    assert "unknown_field" not in updated
    assert row.configs["site_filing"]["icp_url"] == "https://beian.miit.gov.cn"
    assert row.configs["site_filing"]["icp_label"] == "赣ICP备"


def test_site_filing_rejects_unsafe_url_and_number():
    service, _ = _make_service()

    with pytest.raises(ValueError):
        service.update_config("site_filing", {"icp_url": "javascript:alert(1)"})
    with pytest.raises(ValueError):
        service.update_config("site_filing", {"public_security_url": "ftp://example.com"})
    with pytest.raises(ValueError):
        service.update_config("site_filing", {"icp_number": "../../etc/passwd"})


def test_site_filing_allows_clearing_url():
    service, _ = _make_service()
    updated = service.update_config("site_filing", {"icp_url": ""})
    assert updated["icp_url"] == ""


def test_site_filing_sequence_validation():
    """序号只接受 `-数字`；编号本身不再允许短横线（序号已独立存）。"""
    service, _ = _make_service()

    updated = service.update_config("site_filing", {"icp_sequence": "-12"})
    assert updated["icp_sequence"] == "-12"

    # 清空序号是合法操作（部分备案没有网站序号）
    assert service.update_config("site_filing", {"icp_sequence": ""})["icp_sequence"] == ""

    for bad in ("5", "-", "--5", "-abc", "-12345"):
        with pytest.raises(ValueError):
            service.update_config("site_filing", {"icp_sequence": bad})

    # 编号里出现短横线应被拒绝（防止把序号错填进编号）
    with pytest.raises(ValueError):
        service.update_config("site_filing", {"icp_number": "2024039481-5"})
