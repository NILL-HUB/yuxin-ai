import socket

import pytest

from scripts.browser_automation_worker import (
    _is_probably_css,
    _run_playwright,
    _safe_url,
    _session_key,
    _validate_payload,
)


def test_safe_url_allows_public_https():
    assert _safe_url("https://example.com/path") == "https://example.com/path"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://localhost",
        "http://192.168.1.10",
        "http://10.0.0.1",
        "ftp://example.com",
    ],
)
def test_safe_url_rejects_private_or_non_http(url):
    with pytest.raises(ValueError):
        _safe_url(url)


def test_run_playwright_rejects_unsupported_action():
    result = _run_playwright({"action": "delete", "url": "https://example.com"})
    assert result["ok"] is False
    assert "不支持的浏览器操作" in result["error"]


def test_run_playwright_navigate_requires_url():
    result = _run_playwright({"action": "navigate"})
    assert result["ok"] is False
    assert "需要 url" in result["error"]


# ── 代理 fake-IP 环境（2026-10-14 实测：开着 Clash 类代理时公网站点全被误拒） ──


def test_safe_url_allows_fake_ip_range_used_by_proxies(monkeypatch):
    """代理 fake-IP 段（198.18.0.0/15）必须放行：它不是真实可路由网段，
    而 Python 的 ipaddress 会把它判成 is_private——不放行的话，代理环境下
    **任何公网站点**都会被拒绝（浏览器工具整条不可用）。"""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("198.18.0.111", 443))],
    )
    assert _safe_url("https://example.com/path") == "https://example.com/path"


def test_safe_url_rejects_unparseable_resolved_address(monkeypatch):
    """解析结果不是合法 IP（DNS 劫持/异常返回）→ 拒绝（fail-closed，不给 SSRF 留缝）。"""
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("x", 443))])
    with pytest.raises(ValueError, match="解析异常"):
        _safe_url("https://weird.example.com")


# ── 持久会话键（2026-10-30：修复 navigate 后 type 在空白页超时） ──


def test_session_key_prefers_conversation_id():
    assert (
        _session_key(
            {
                "session_id": "conv-1",
                "device_id": "device-1",
                "requester": "acct-1",
            }
        )
        == "conv-1"
    )


def test_session_key_falls_back_to_device_then_requester():
    assert _session_key({"device_id": "device-1", "requester": "acct-1"}) == "device-1"
    assert _session_key({"requester": "acct-1"}) == "acct-1"
    assert _session_key({}) == "default"


def test_validate_payload_allows_screenshot_and_session_control():
    assert _validate_payload({"action": "screenshot"}) is None
    assert _validate_payload({"action": "close"}) is None
    assert _validate_payload({"action": "cancel"}) is None


def test_validate_payload_requires_text_for_type():
    error = _validate_payload({"action": "type", "selector": "#email", "text": ""})
    assert error is not None
    assert "text" in error["error"]


def test_probably_css_distinguishes_text_from_selectors():
    assert _is_probably_css("#email") is True
    assert _is_probably_css('input[type="email"]') is True
    assert _is_probably_css("登录") is False
    assert _is_probably_css("Sign in") is False
