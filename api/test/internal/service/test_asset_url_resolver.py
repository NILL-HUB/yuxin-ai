"""存储 URL 刷新：过期 COS 预签名 URL 必须按 key 重新签名。"""

from internal.lib.asset_url_resolver import (
    refresh_asset_url,
    refresh_asset_urls_in_text,
)
from internal.service.cos_service import CosService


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
