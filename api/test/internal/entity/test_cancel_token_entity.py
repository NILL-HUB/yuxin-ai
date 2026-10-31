"""CancelToken：跨进程停止（外部检查）与节流。"""

import time

from internal.entity.cancel_token_entity import CancelToken


def test_cancel_token_without_external_check_keeps_legacy_behavior():
    token = CancelToken()

    assert token.is_cancelled() is False
    token.cancel()
    assert token.is_cancelled() is True
    token.reset()
    assert token.is_cancelled() is False


def test_cancel_token_honors_external_stop_source():
    calls = {"count": 0}

    def _external_check() -> bool:
        calls["count"] += 1
        return True

    token = CancelToken(external_check=_external_check, external_check_interval=0)

    assert token.is_cancelled() is True
    assert token.is_cancelled() is True
    # 第一次命中后 Event 已置位，不再重复访问外部源
    assert calls["count"] == 1


def test_cancel_token_throttles_external_checks():
    calls = {"count": 0}

    def _external_check() -> bool:
        calls["count"] += 1
        return False

    token = CancelToken(external_check=_external_check, external_check_interval=0.2)

    assert token.is_cancelled() is False
    assert calls["count"] == 1
    # 间隔内重复调用不访问外部源（LLM 每个 chunk 都会调）
    assert token.is_cancelled() is False
    assert calls["count"] == 1
    time.sleep(0.21)
    assert token.is_cancelled() is False
    assert calls["count"] == 2


def test_cancel_token_ignores_external_check_errors():
    def _boom() -> bool:
        raise RuntimeError("redis down")

    token = CancelToken(external_check=_boom, external_check_interval=0)

    assert token.is_cancelled() is False
