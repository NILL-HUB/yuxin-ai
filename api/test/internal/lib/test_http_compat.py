"""requests 兼容层最小契约测试。"""
from __future__ import annotations

import json

import pytest

from internal.lib import http_compat


def test_get_merges_params_and_parses_json(monkeypatch):
    captured = {}

    def _fake_fetch(url, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        return json.dumps({"ok": True}).encode(), {"Content-Type": "application/json"}, 200

    monkeypatch.setattr(http_compat, "fetch_bytes", _fake_fetch)
    response = http_compat.get("https://x.test/a?x=1", params={"q": "中文"})

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert "q=%E4%B8%AD%E6%96%87" in captured["url"]
    assert captured["url"].count("?") == 1


def test_raise_for_status_exposes_response_json(monkeypatch):
    monkeypatch.setattr(
        http_compat,
        "fetch_bytes",
        lambda *_a, **_k: (b'{"error":"bad"}', {"Content-Type": "application/json"}, 400),
    )

    response = http_compat.post("https://x.test", json={"a": 1})
    with pytest.raises(http_compat.HTTPError) as exc:
        response.raise_for_status()

    assert exc.value.response.status_code == 400
    assert exc.value.response.json() == {"error": "bad"}


def test_timeout_maps_to_requests_timeout(monkeypatch):
    from internal.lib.http_client import HttpFetchError

    def _timeout(*_a, **_k):
        raise HttpFetchError("timeout", timeout=True)

    monkeypatch.setattr(http_compat, "fetch_bytes", _timeout)

    with pytest.raises(http_compat.exceptions.Timeout):
        http_compat.get("https://x.test")


def test_session_context_manager(monkeypatch):
    monkeypatch.setattr(
        http_compat,
        "fetch_bytes",
        lambda *_a, **_k: (b"ok", {}, 200),
    )
    with http_compat.Session() as session:
        response = session.get("https://x.test")
    assert response.text == "ok"
