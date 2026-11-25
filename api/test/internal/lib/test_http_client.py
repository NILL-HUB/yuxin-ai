"""统一 HttpClient：DNS 限时与总 deadline 回归测试。"""
from __future__ import annotations

import time

import pytest

from internal.lib import http_client


class _SlowResponse:
    headers = {"Content-Type": "text/plain"}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size):
        time.sleep(0.2)
        return b"chunk"


def test_resolve_host_ips_has_timeout(monkeypatch):
    def _hang(*_args, **_kwargs):
        time.sleep(0.5)
        return []

    monkeypatch.setattr(http_client.socket, "getaddrinfo", _hang)
    started = time.monotonic()
    ips, error = http_client.resolve_host_ips("example.com", timeout=0.05)
    elapsed = time.monotonic() - started

    assert ips is None
    assert "解析超时" in error
    assert elapsed < 0.5


def test_fetch_bytes_total_deadline(monkeypatch):
    monkeypatch.setattr(http_client, "resolve_host_ips", lambda *_a, **_k: ({"1.2.3.4"}, ""))
    monkeypatch.setattr(
        http_client.urllib.request, "urlopen", lambda *_a, **_k: _SlowResponse()
    )

    with pytest.raises(http_client.HttpFetchError) as exc:
        http_client.fetch_bytes("http://example.com/page", deadline=time.monotonic() + 0.35)

    assert exc.value.timeout is True


def test_fetch_bytes_success(monkeypatch):
    class _Response:
        headers = {"Content-Type": "text/plain"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _size):
            if getattr(self, "_done", False):
                return b""
            self._done = True
            return b"hello"

    monkeypatch.setattr(http_client, "resolve_host_ips", lambda *_a, **_k: ({"1.2.3.4"}, ""))
    monkeypatch.setattr(http_client.urllib.request, "urlopen", lambda *_a, **_k: _Response())

    body, headers, status = http_client.fetch_bytes("http://example.com/page")

    assert body == b"hello"
    assert headers.get("Content-Type") == "text/plain"
    assert status == 200
