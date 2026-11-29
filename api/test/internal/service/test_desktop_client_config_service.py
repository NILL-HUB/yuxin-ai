"""桌面客户端配置服务：gateway_mode 读取与校验（DB 优先、env 兜底、默认 off）。"""

import pytest

from internal.service.desktop_client_config_service import (
    DesktopClientConfigService,
    _normalize_gateway_mode,
)


def _service() -> DesktopClientConfigService:
    # 直连 DB session 的构造在单测中无意义：直接构造实例并覆盖 get_config
    return DesktopClientConfigService.__new__(DesktopClientConfigService)


def test_resolve_gateway_mode_prefers_db_value(monkeypatch):
    service = _service()
    monkeypatch.setattr(DesktopClientConfigService, "get_config", lambda self: {"gateway_mode": "Prefer"})

    assert service.resolve_gateway_mode() == "prefer"


def test_resolve_gateway_mode_env_fallback_and_default_off(monkeypatch):
    service = _service()
    monkeypatch.setattr(DesktopClientConfigService, "get_config", lambda self: {"gateway_mode": "bogus"})

    monkeypatch.setenv("DESKTOP_GATEWAY_MODE", "fallback")
    assert service.resolve_gateway_mode() == "fallback"

    monkeypatch.delenv("DESKTOP_GATEWAY_MODE", raising=False)
    assert service.resolve_gateway_mode() == "off"


def test_resolve_gateway_mode_fail_safe_when_db_unavailable(monkeypatch):
    service = _service()

    def _boom(self):
        raise RuntimeError("db down")

    monkeypatch.setattr(DesktopClientConfigService, "get_config", _boom)
    monkeypatch.setenv("DESKTOP_GATEWAY_MODE", "prefer")
    assert service.resolve_gateway_mode() == "prefer"

    monkeypatch.delenv("DESKTOP_GATEWAY_MODE", raising=False)
    assert service.resolve_gateway_mode() == "off"


def test_normalize_gateway_mode_rejects_invalid():
    assert _normalize_gateway_mode("OFF") == "off"
    assert _normalize_gateway_mode(" prefer ") == "prefer"
    with pytest.raises(ValueError):
        _normalize_gateway_mode("fast")


# ---------------------------------------------------------------------------
# 客户端下载信息（GET /client-downloads 的数据层）
# ---------------------------------------------------------------------------
class _FakeResponse:
    def __init__(self, text: str):
        self.text = text

    def raise_for_status(self):
        return None


def _service_with_config(monkeypatch, config: dict) -> DesktopClientConfigService:
    from internal.service import desktop_client_config_service as module

    module._LATEST_YML_CACHE.clear()
    service = DesktopClientConfigService.__new__(DesktopClientConfigService)
    monkeypatch.setattr(DesktopClientConfigService, "get_config", lambda self: {**module.DEFAULT_KEYS, **config})
    return service


def test_resolve_downloads_should_return_explicit_urls(monkeypatch):
    service = _service_with_config(
        monkeypatch,
        {
            "download_enabled": True,
            "desktop_download_url": "https://cdn.example.com/yujianwo-setup.exe",
            "desktop_version": "0.1.51",
            "android_download_url": "https://cdn.example.com/yujianwo.apk",
            "android_version": "0.1.3",
        },
    )

    result = service.resolve_downloads()

    assert result["enabled"] is True
    # icon_url 由 resolve_client_assets 统一注入（admin 可单独配图标），
    # 未配置时为空串、前端回退内置图。
    assert result["desktop"] == {
        "available": True,
        "url": "https://cdn.example.com/yujianwo-setup.exe",
        "version": "0.1.51",
        "size": 0,
        "source": "config",
        "icon_url": "",
    }
    assert result["android"]["available"] is True
    assert result["android"]["url"] == "https://cdn.example.com/yujianwo.apk"


def test_resolve_downloads_should_parse_latest_yml_when_desktop_url_missing(monkeypatch):
    import requests

    service = _service_with_config(
        monkeypatch,
        {
            "download_enabled": True,
            "update_feed_url": "https://cdn.example.com/desktop-updates",
        },
    )
    yml = (
        "version: 0.1.51\n"
        "files:\n"
        "  - url: yujianwo-setup-0.1.51.exe\n"
        "    size: 433835312\n"
        "path: yujianwo-setup-0.1.51.exe\n"
    )
    monkeypatch.setattr(requests, "get", lambda url, timeout=5: _FakeResponse(yml))

    result = service.resolve_downloads()

    assert result["desktop"]["available"] is True
    assert result["desktop"]["url"] == "https://cdn.example.com/desktop-updates/yujianwo-setup-0.1.51.exe"
    assert result["desktop"]["version"] == "0.1.51"
    assert result["desktop"]["size"] == 433835312
    assert result["desktop"]["source"] == "latest_yml"


def test_resolve_downloads_should_hide_platforms_when_disabled(monkeypatch):
    service = _service_with_config(
        monkeypatch,
        {
            "download_enabled": False,
            "desktop_download_url": "https://cdn.example.com/setup.exe",
            "android_download_url": "https://cdn.example.com/app.apk",
        },
    )

    result = service.resolve_downloads()

    assert result["enabled"] is False
    assert result["desktop"]["available"] is False
    assert result["android"]["available"] is False


def test_resolve_downloads_should_degrade_when_latest_yml_fails(monkeypatch):
    import requests

    service = _service_with_config(
        monkeypatch,
        {
            "download_enabled": True,
            "update_feed_url": "https://cdn.example.com/desktop-updates",
        },
    )

    def _boom(*_args, **_kwargs):
        raise RuntimeError("feed down")

    monkeypatch.setattr(requests, "get", _boom)

    result = service.resolve_downloads()

    assert result["enabled"] is True
    assert result["desktop"]["available"] is False
    assert result["android"]["available"] is False


def test_resolve_downloads_should_not_call_feed_when_desktop_url_explicit(monkeypatch):
    import requests

    service = _service_with_config(
        monkeypatch,
        {
            "download_enabled": True,
            "desktop_download_url": "https://cdn.example.com/setup.exe",
            "update_feed_url": "https://cdn.example.com/desktop-updates",
        },
    )
    monkeypatch.setattr(
        requests,
        "get",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("不应回源 latest.yml")),
    )

    result = service.resolve_downloads()

    assert result["desktop"]["source"] == "config"
