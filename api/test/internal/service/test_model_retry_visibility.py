"""模型重试可见事件：退避前必须通知 Agent 层（用户能看到「正在重试」）。"""

from __future__ import annotations

import pytest

from internal.core.agent.retry_notifier import (
    reset_retry_notifier,
    set_retry_notifier,
)
from internal.service.language_model_service import RuntimeFallbackLanguageModelProxy


class _ProxyStub:
    """只复用代理的退避/通知方法，不构造真实模型。"""

    _retry_attempts = 3
    _retry_wait_ms = staticmethod(lambda exc, attempt_index: 500)
    _wait_before_retry = RuntimeFallbackLanguageModelProxy._wait_before_retry
    _notify_retry = RuntimeFallbackLanguageModelProxy._notify_retry


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    import internal.service.language_model_service as lms

    monkeypatch.setattr(lms._time, "sleep", lambda seconds: None)


def test_retry_notifier_receives_attempt_and_delay():
    events: list[dict] = []
    token = set_retry_notifier(events.append)
    try:
        delay = _ProxyStub()._wait_before_retry(ConnectionResetError("reset"), 0)
    finally:
        reset_retry_notifier(token)

    assert delay == 500
    assert events == [
        {
            "attempt": 1,
            "max_attempts": 3,
            "delay_ms": 500,
            "reason": "transient",
        }
    ]


def test_retry_without_notifier_is_silent():
    # 定时任务/非对话调用没有发布器：不能因为可观测性缺失而抛错
    delay = _ProxyStub()._wait_before_retry(TimeoutError("timed out"), 1)
    assert delay == 500


def test_last_attempt_does_not_notify():
    """最后一次尝试失败后直接进入 Key/模型兜底，不再空等或提示重试。"""
    events: list[dict] = []
    token = set_retry_notifier(events.append)
    try:
        delay = _ProxyStub()._wait_before_retry(ConnectionResetError("reset"), 2)
    finally:
        reset_retry_notifier(token)

    assert delay == 0
    assert events == []
