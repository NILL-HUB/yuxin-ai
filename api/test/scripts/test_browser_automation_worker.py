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


# ── 空闲回收语义（2026-12-11：工作台截图轮询不能续命） ──


def test_screenshot_polling_does_not_extend_last_action():
    from scripts.browser_automation_worker import _Session, _mark_touch

    session = _Session("conv-1", object(), object())
    session.last_action = 100.0
    session.last_used = 100.0

    _mark_touch(session, "screenshot", now=200.0)
    assert session.last_used == 200.0
    assert session.last_action == 100.0, "截图轮询只算查看，不能续空闲回收的计时"

    _mark_touch(session, "click_xy", now=300.0)
    assert session.last_action == 300.0, "真实动作必须续命"


# ── 工作台手动接管动作（2026-12-11） ──


def test_manual_actions_payload_validation():
    assert _validate_payload({"action": "click_xy", "x": 10, "y": 20}) is None
    assert "x/y" in _validate_payload({"action": "click_xy"})["error"]

    assert _validate_payload({"action": "type_text", "text": "验证码"}) is None
    assert "text" in _validate_payload({"action": "type_text"})["error"]

    assert _validate_payload({"action": "press_key", "text": "Enter"}) is None
    assert _validate_payload({"action": "press_key", "key": "Escape"}) is None
    assert "按键" in _validate_payload({"action": "press_key"})["error"]


def test_upload_download_payload_validation():
    """P0 worker 也支持云端文件互传（2026-12-12）：校验 base64/selector/文件名。"""
    assert (
        _validate_payload(
            {
                "action": "upload_file",
                "selector": "#file",
                "file_name": "a.txt",
                "file_b64": "aGVsbG8=",
            }
        )
        is None
    )
    assert "selector" in _validate_payload({"action": "upload_file"})["error"]
    assert "file_b64" in _validate_payload(
        {"action": "upload_file", "selector": "#file", "file_name": "a.txt"}
    )["error"]
    assert "file_name" in _validate_payload(
        {"action": "upload_file", "selector": "#file", "file_b64": "aGVsbG8="}
    )["error"]
    assert "selector" in _validate_payload({"action": "download_file"})["error"]
    assert _validate_payload({"action": "download_file", "selector": "#link"}) is None


# ── 会话策略（2026-12-12：只读 / 域名白名单） ──


def test_policy_origin_normalization_and_blocking():
    from scripts.browser_policy import (
        normalize_origin,
        normalize_origins,
        policy_block_reason,
    )

    assert normalize_origin("https://Example.com:443/a") == "https://example.com"
    assert normalize_origin("http://example.com:80") == "http://example.com"
    assert normalize_origin("http://example.com:8080") == "http://example.com:8080"
    assert normalize_origin("file:///etc/passwd") == ""
    assert normalize_origins(
        ["https://a.com", "https://a.com/", "bad", "http://b.com:80"]
    ) == ("https://a.com", "http://b.com")

    assert policy_block_reason(
        read_only=True, allowed_origins=(), action="click"
    )
    assert (
        policy_block_reason(read_only=True, allowed_origins=(), action="navigate")
        == ""
    )
    assert policy_block_reason(
        read_only=False,
        allowed_origins=("https://a.com",),
        action="navigate",
        target_url="https://b.com/x",
    )
    assert (
        policy_block_reason(
            read_only=False,
            allowed_origins=("https://a.com",),
            action="navigate",
            target_url="https://a.com/x",
        )
        == ""
    )


# ── 多标签（2026-12-12） ──


def test_tabs_and_close_tab_payload_validation():
    assert _validate_payload({"action": "tabs"}) is None
    assert "tab" in _validate_payload({"action": "close_tab"})["error"]
    assert _validate_payload({"action": "close_tab", "tab": "tab-2"}) is None
