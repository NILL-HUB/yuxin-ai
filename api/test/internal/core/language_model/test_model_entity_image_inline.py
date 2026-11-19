"""模型输入图片内联（data URI）测试。

背景：私有 COS 签名 URL / 跨境访问会让模型网关下载图片失败，整轮请求 400
（opencode 实测 media_fetch_failed）。内联是唯一可靠路径。
"""

import pytest

from internal.core.language_model.entities import model_entity
from internal.exception import FailException


class _FakeResponse:
    def __init__(self, content: bytes, content_type: str = "image/png") -> None:
        self.content = content
        self.headers = {"Content-Type": content_type}

    def raise_for_status(self) -> None:
        return None


def test_data_uri_passthrough():
    uri = "data:image/png;base64,AAAA"
    assert model_entity._normalize_image_url_for_llm(uri) == uri


def test_local_path_rejected():
    with pytest.raises(FailException):
        model_entity._normalize_image_url_for_llm("https://example.com/upload-files/local/a.png")


def test_inline_http_image(monkeypatch):
    model_entity._INLINE_IMAGE_CACHE.clear()
    calls = {"n": 0}

    def _fake_get(url, timeout=15):
        calls["n"] += 1
        return _FakeResponse(b"\x89PNG\r\n\x1a\n", "image/png")

    monkeypatch.setattr("requests.get", _fake_get)
    result = model_entity._normalize_image_url_for_llm("https://cdn.example.com/a.png")
    assert result.startswith("data:image/png;base64,")
    # 第二次命中缓存，不再发起请求
    model_entity._normalize_image_url_for_llm("https://cdn.example.com/a.png")
    assert calls["n"] == 1


def test_download_failure_falls_back_to_url(monkeypatch):
    model_entity._INLINE_IMAGE_CACHE.clear()

    def _boom(url, timeout=15):
        raise RuntimeError("network down")

    monkeypatch.setattr("requests.get", _boom)
    url = "https://cdn.example.com/broken.png"
    assert model_entity._normalize_image_url_for_llm(url) == url


def test_oversize_image_falls_back_to_url(monkeypatch):
    model_entity._INLINE_IMAGE_CACHE.clear()
    big = b"x" * (model_entity._MAX_INLINE_IMAGE_BYTES + 1)

    monkeypatch.setattr("requests.get", lambda url, timeout=15: _FakeResponse(big))
    url = "https://cdn.example.com/huge.png"
    assert model_entity._normalize_image_url_for_llm(url) == url


def test_content_type_fallback_by_extension(monkeypatch):
    model_entity._INLINE_IMAGE_CACHE.clear()

    monkeypatch.setattr(
        "requests.get",
        lambda url, timeout=15: _FakeResponse(b"jpegdata", "application/octet-stream"),
    )
    result = model_entity._normalize_image_url_for_llm("https://cdn.example.com/c.jpg")
    assert result.startswith("data:image/jpeg;base64,")
