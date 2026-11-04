"""存储 URL 刷新：过期 COS 预签名 URL 必须按 key 重新签名。"""

from internal.lib.asset_url_resolver import (
    refresh_asset_url,
    refresh_asset_urls_in_text,
)
from internal.service.cos_service import CosService
from internal.service.storage.local_storage_service import LocalStorageService


def test_refresh_asset_url_re_signs_cos_url(monkeypatch):
    captured = {}

    def _fake_get_file_url(key):
        captured["key"] = key
        return "https://cos.example/fresh.png"

    monkeypatch.setattr(CosService, "get_file_url", classmethod(lambda cls, key: _fake_get_file_url(key)))

    old = "https://bucket.cos.ap-guangzhou.myqcloud.com/2026/11/02/generated-images/a.png?q-signature=old"
    assert refresh_asset_url(old) == "https://cos.example/fresh.png"
    assert captured["key"] == "2026/11/02/generated-images/a.png"


def test_refresh_asset_url_keeps_non_cos_urls(monkeypatch):
    monkeypatch.setattr(
        CosService,
        "get_file_url",
        classmethod(lambda cls, key: (_ for _ in ()).throw(AssertionError("不应调用"))),
    )
    assert refresh_asset_url("https://picsum.photos/400?random=avatar") == "https://picsum.photos/400?random=avatar"
    assert refresh_asset_url("/builtin-tools/time/icon") == "/builtin-tools/time/icon"
    assert refresh_asset_url("") == ""


def test_refresh_asset_urls_in_text_replaces_markdown_and_bare_links(monkeypatch):
    monkeypatch.setattr(
        CosService,
        "get_file_url",
        classmethod(lambda cls, key: f"https://cos.example/{key}"),
    )
    text = (
        "![图](https://bucket.cos.ap-guangzhou.myqcloud.com/2026/a.png?q-signature=old) "
        "裸链 https://bucket.cos.ap-guangzhou.myqcloud.com/2026/b.pdf?q-signature=old"
    )
    refreshed = refresh_asset_urls_in_text(text)
    assert "https://cos.example/2026/a.png" in refreshed
    assert "https://cos.example/2026/b.pdf" in refreshed
    assert "q-signature=old" not in refreshed


def test_refresh_asset_url_re_signs_local_storage_url(monkeypatch):
    captured = {}

    def _fake_get_file_url(cls, key, download_name=None):
        captured["key"] = key
        return f"/storage/local/{key}?exp=999&sig=fresh"

    monkeypatch.setattr(LocalStorageService, "get_file_url", classmethod(_fake_get_file_url))

    old = "/storage/local/2026/08/07/icons/e13e7114.png?exp=1&sig=expired"
    assert refresh_asset_url(old) == "/storage/local/2026/08/07/icons/e13e7114.png?exp=999&sig=fresh"
    assert captured["key"] == "2026/08/07/icons/e13e7114.png"


def test_refresh_asset_url_re_signs_bare_local_path(monkeypatch):
    """历史数据里可能有完全没签名的裸路径（直接 403），同样按 key 重签。"""
    monkeypatch.setattr(
        LocalStorageService,
        "get_file_url",
        classmethod(lambda cls, key, download_name=None: f"/storage/local/{key}?exp=1&sig=x"),
    )
    assert (
        refresh_asset_url("/storage/local/2026/08/07/icons/bare.png")
        == "/storage/local/2026/08/07/icons/bare.png?exp=1&sig=x"
    )


def test_refresh_asset_url_preserves_local_absolute_origin(monkeypatch):
    monkeypatch.setattr(
        LocalStorageService,
        "get_file_url",
        classmethod(lambda cls, key, download_name=None: f"/storage/local/{key}?exp=1&sig=x"),
    )
    old = "https://api.example.com/storage/local/2026/a.png?exp=0&sig=old"
    assert (
        refresh_asset_url(old)
        == "https://api.example.com/storage/local/2026/a.png?exp=1&sig=x"
    )


def test_refresh_asset_urls_in_text_refreshes_relative_local_path(monkeypatch):
    monkeypatch.setattr(
        LocalStorageService,
        "get_file_url",
        classmethod(lambda cls, key, download_name=None: f"/storage/local/{key}?exp=1&sig=x"),
    )
    text = "看图 ![x](/storage/local/2026/a.png?exp=0&sig=old) 完"
    refreshed = refresh_asset_urls_in_text(text)
    assert "/storage/local/2026/a.png?exp=1&sig=x" in refreshed
    assert "sig=old" not in refreshed
