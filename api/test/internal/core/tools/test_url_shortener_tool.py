"""短链接工具：返回统一的 JSON 信封（ok / error），不再返回纯文本。"""

import json

import pytest


def _tool():
    from internal.core.tools.builtin_tools.providers.urlshortener.url_shortener import (
        URLShortenerTool,
    )

    return URLShortenerTool()


def test_shortener_requires_url():
    payload = json.loads(_tool()._run(url=""))
    assert payload["ok"] is False
    assert payload["error"]


def test_shortener_rejects_non_http_url():
    payload = json.loads(_tool()._run(url="not-a-url"))
    assert payload["ok"] is False
    assert "http" in payload["error"]


def test_shortener_success_envelope(monkeypatch):
    import importlib

    mod = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.urlshortener.url_shortener"
    )

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"result_url": "https://sho.rt/abc"}

    monkeypatch.setattr(mod.requests, "post", lambda *a, **kw: _Resp())

    payload = json.loads(_tool()._run(url="https://www.example.com/a/very/long/path"))

    assert payload["ok"] is True
    assert payload["short_url"] == "https://sho.rt/abc"
    assert "https://sho.rt/abc" in payload["message"]
    # 短链不是文件产物，不应混进 artifacts
    assert "artifacts" not in payload


def test_shortener_upstream_failure_is_structured(monkeypatch):
    import importlib

    mod = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.urlshortener.url_shortener"
    )

    def _boom(*a, **kw):
        raise RuntimeError("network down")

    monkeypatch.setattr(mod.requests, "post", _boom)

    payload = json.loads(_tool()._run(url="https://www.example.com"))

    assert payload["ok"] is False
    assert "network down" in payload["error"]
