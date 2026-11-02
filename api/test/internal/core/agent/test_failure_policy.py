"""Agent 失败分类与恢复策略单测（任务层语义的回归护栏）。"""

from __future__ import annotations

import json

import pytest

from internal.core.agent.failure_policy import (
    MAX_TOOL_RETRIES,
    action_signature,
    classify_exception,
    classify_tool_payload,
    extract_retry_after_ms,
    is_idempotent_tool_call,
    retry_delay_ms,
)


class _HttpError(Exception):
    def __init__(self, status_code: int, message: str = "", headers: dict | None = None):
        super().__init__(message or f"HTTP {status_code}")
        self.status_code = status_code
        if headers is not None:
            self.headers = headers


@pytest.mark.parametrize(
    ("exc", "kind", "retryable", "code"),
    [
        (_HttpError(429, "rate limit"), "rate_limit", True, "model_rate_limited"),
        (_HttpError(503, "server error"), "server_error", True, "model_server_error"),
        (_HttpError(529, "overloaded"), "overloaded", True, "model_overloaded"),
        (_HttpError(401, "unauthorized"), "auth", False, "model_auth_failed"),
        (_HttpError(403, "permission denied"), "auth", False, "model_auth_failed"),
        (ConnectionResetError("Connection reset by peer"), "transient", True, "network_error"),
        (TimeoutError("timed out"), "timeout", True, "agent_timeout"),
        (RuntimeError("context_length_exceeded"), "context_exceeded", False, "context_exceeded"),
        (RuntimeError("desktop_offline"), "capability_unavailable", False, "capability_unavailable"),
        (RuntimeError("captcha verification failed"), "blocked", False, "blocked"),
        (RuntimeError("cancelled by user"), "cancelled", False, "cancelled"),
    ],
)
def test_classify_exception_matrix(exc, kind, retryable, code):
    info = classify_exception(exc, source="model" if "model" in code else "tool")
    assert info.kind == kind
    assert info.retryable is retryable
    assert info.code == code
    assert info.user_hint


def test_quota_exhaustion_is_never_retryable():
    info = classify_exception(RuntimeError("insufficient_quota: 余额不足"))
    assert info.kind == "rate_limit"
    assert info.retryable is False
    assert info.code == "quota_exhausted"


def test_retry_after_header_is_honoured_and_capped():
    exc = _HttpError(429, "rate limit", headers={"retry-after": "3"})
    assert extract_retry_after_ms(exc) == 3000

    exc_ms = _HttpError(429, "rate limit", headers={"retry-after-ms": "1500"})
    assert extract_retry_after_ms(exc_ms) == 1500

    huge = _HttpError(429, "rate limit", headers={"retry-after": "120"})
    assert extract_retry_after_ms(huge) == 30_000


def test_retry_delay_grows_and_caps():
    assert retry_delay_ms(1, base_ms=500, cap_ms=3000, jitter_ratio=0) == 500
    assert retry_delay_ms(2, base_ms=500, cap_ms=3000, jitter_ratio=0) == 1000
    assert retry_delay_ms(3, base_ms=500, cap_ms=3000, jitter_ratio=0) == 2000
    assert retry_delay_ms(10, base_ms=500, cap_ms=3000, jitter_ratio=0) == 3000
    # Retry-After 优先，但仍受 30s 上限约束
    assert retry_delay_ms(1, base_ms=500, cap_ms=3000, retry_after_ms=5000, jitter_ratio=0) == 5000


def test_classify_tool_payload_prefers_tool_facts():
    captcha = classify_tool_payload(
        {"ok": False, "error_code": "captcha_blocked", "error": "人机验证"}, tool_name="browser_action"
    )
    assert captcha is not None
    assert captcha.kind == "blocked"
    assert captcha.retryable is False

    device = classify_tool_payload({"ok": False, "error_code": "device_required"})
    assert device is not None
    assert device.kind == "capability_unavailable"
    assert device.retryable is False

    budget = classify_tool_payload(
        {"ok": False, "error_code": "browser_action_budget_exceeded"}
    )
    assert budget is not None
    assert budget.retryable is False

    transient = classify_tool_payload(
        {"ok": False, "error": "Connection reset by peer"}, tool_name="web_search"
    )
    assert transient is not None
    assert transient.retryable is True
    assert transient.kind == "transient"

    # 工具显式声明 retryable 时以工具为准（例如网关已经判断过）
    override = classify_tool_payload(
        {"ok": False, "error": "weird", "error_code": "browser_flaky", "retryable": True}
    )
    assert override is not None
    assert override.retryable is True
    assert override.code == "browser_flaky"


def test_classify_tool_payload_ignores_success():
    assert classify_tool_payload({"ok": True, "title": "ok"}) is None
    assert classify_tool_payload(json.dumps({"ok": True})) is None
    assert classify_tool_payload("plain text", tool_name="x") is None


def test_idempotent_policy_protects_side_effects():
    assert is_idempotent_tool_call("web_search", {}) is True
    assert is_idempotent_tool_call("browser_action", {"action": "snapshot"}) is True
    assert is_idempotent_tool_call("browser_action", {"action": "navigate"}) is True
    assert is_idempotent_tool_call("browser_action", {"action": "click"}) is False
    assert is_idempotent_tool_call("browser_action", {"action": "type"}) is False
    assert is_idempotent_tool_call("os_terminal", {"command": "rm x"}) is False
    assert is_idempotent_tool_call("publish_video", {}) is False
    assert MAX_TOOL_RETRIES >= 1


def test_action_signature_is_stable_across_key_order():
    first = action_signature("browser_action", {"action": "click", "selector": "#login"})
    second = action_signature("browser_action", {"selector": "#login", "action": "click"})
    assert first == second
    assert action_signature("browser_action", {"action": "click"}).startswith(
        "browser_action:"
    )


def test_strip_system_failure_text_keeps_user_goal_and_real_output():
    from internal.core.agent.failure_policy import strip_system_failure_text

    text = (
        "已经为你生成两版小红书封面图。\n\n"
        "当前会话在云端执行，但你还没有选择桌面设备。本机操作必须先选择一台桌面设备"
        "（或使用桌面客户端）后重试；云端只会执行浏览器等云端能力，不会自动挑一台电脑"
        "代替你操作。"
    )

    cleaned = strip_system_failure_text(text)

    assert "两版小红书封面图" in cleaned
    assert "桌面设备" not in cleaned


def test_strip_system_failure_text_returns_empty_when_only_failure():
    from internal.core.agent.failure_policy import strip_system_failure_text

    cleaned = strip_system_failure_text(
        "任务已停止：不会再用终端、沙箱或静态抓取替代执行。"
        "请先在桌面端启动并登录后重试，或告诉我改用其他方案。"
    )

    assert cleaned == ""


def test_strip_system_failure_text_does_not_touch_user_authored_failure_words():
    from internal.core.agent.failure_policy import strip_system_failure_text

    text = "用户说：这次登录失败了，帮我看看原因。"

    assert strip_system_failure_text(text) == text
