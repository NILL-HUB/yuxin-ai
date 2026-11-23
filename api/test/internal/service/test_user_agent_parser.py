"""User-Agent 解析：登录记录/设备列表的语义化设备信息。"""
from __future__ import annotations

from internal.service.user_agent_parser import parse_user_agent

WINDOWS_EDGE = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.3537.71"
)
MAC_CHROME = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)
IPHONE_SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)
ANDROID_CHROME = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8 Pro Build/UQ1A.240205.004) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Mobile Safari/537.36"
)
DESKTOP_ELECTRON = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) yujianwo-desktop/0.1.48 Chrome/150.0.0.0 Safari/537.36"
)


def test_windows_edge_should_show_browser_and_os():
    parsed = parse_user_agent(WINDOWS_EDGE)

    assert parsed["client_kind"] == "web"
    assert parsed["browser"] == {"name": "Edge", "version": "141.0.3537.71"}
    # UA 的 NT 10.0 无法区分 Windows 10/11，不展示为版本号
    assert parsed["os"] == {"name": "Windows", "version": ""}
    assert parsed["device_label"] == "Edge 141.0.3537.71 · Windows"


def test_macos_chrome_should_show_os_version():
    parsed = parse_user_agent(MAC_CHROME)

    assert parsed["browser"]["name"] == "Chrome"
    assert parsed["os"] == {"name": "macOS", "version": "14.5"}
    assert parsed["device_label"] == "Chrome 141.0.0.0 · macOS"


def test_iphone_should_report_ios_and_model():
    parsed = parse_user_agent(IPHONE_SAFARI)

    assert parsed["client_kind"] == "mobile"
    assert parsed["os"] == {"name": "iOS", "version": "17.5"}
    assert parsed["device_model"] == "iPhone"


def test_android_should_extract_phone_model():
    parsed = parse_user_agent(ANDROID_CHROME)

    assert parsed["client_kind"] == "mobile"
    assert parsed["os"] == {"name": "Android", "version": "14"}
    assert parsed["device_model"] == "Pixel 8 Pro"
    assert "Pixel 8 Pro" in parsed["device_label"]


def test_desktop_client_should_be_marked_and_versioned():
    parsed = parse_user_agent(DESKTOP_ELECTRON)

    assert parsed["client_kind"] == "desktop"
    assert parsed["browser"] == {"name": "Desktop", "version": "0.1.48"}
    assert parsed["device_label"] == "Desktop v0.1.48 · Windows"


def test_empty_or_unknown_ua_should_fallback():
    for value in ("", "unknown", None):
        parsed = parse_user_agent(value)
        assert parsed["client_kind"] == "unknown"
        assert parsed["device_label"] == ""
