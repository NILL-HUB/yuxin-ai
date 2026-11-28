"""GET /desktop-config：桌面客户端引导配置接口（公开、无鉴权）。"""

import asyncio

from app.http import asgi_app


def _set_desktop_api_origin(value: str) -> None:
    from internal.service.desktop_client_config_service import DesktopClientConfigService

    DesktopClientConfigService().update_config({"api_origin": value})


def test_desktop_config_returns_same_origin():
    async def _run():
        async with asgi_app.quart_app.test_client() as client:
            resp = await client.get("/desktop-config")
            return resp, await resp.json

    resp, data = asyncio.run(_run())
    assert resp.status_code == 200
    assert data["code"] == "success"
    body = data["data"]
    assert body["app_name"]
    assert body["api_origin"]
    assert body["api_prefix"] == "/api"


def test_desktop_config_uses_x_forwarded_headers():
    async def _run():
        async with asgi_app.quart_app.test_client() as client:
            resp = await client.get(
                "/desktop-config",
                headers={
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-Host": "openllm.cloud",
                },
            )
            return resp, await resp.json

    resp, data = asyncio.run(_run())
    assert resp.status_code == 200
    assert data["code"] == "success"
    body = data["data"]
    assert body["api_origin"] == "https://openllm.cloud"


def test_desktop_config_uses_configured_api_origin():
    _set_desktop_api_origin("http://127.0.0.1:5001")
    try:
        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get(
                    "/desktop-config",
                    headers={
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": "openllm.cloud",
                    },
                )
                return resp, await resp.json

        resp, data = asyncio.run(_run())
        assert resp.status_code == 200
        assert data["code"] == "success"
        assert data["data"]["api_origin"] == "http://127.0.0.1:5001"
    finally:
        _set_desktop_api_origin("")


def _set_desktop_update_config(enabled: bool, feed_url: str) -> None:
    from internal.service.desktop_client_config_service import DesktopClientConfigService

    DesktopClientConfigService().update_config(
        {"update_enabled": enabled, "update_feed_url": feed_url}
    )


def test_update_manifest_defaults_to_disabled():
    _set_desktop_update_config(False, "")
    try:
        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get("/desktop/update-manifest")
                return resp, await resp.json

        resp, data = asyncio.run(_run())
        assert resp.status_code == 200
        assert data["code"] == "success"
        assert data["data"] == {"enabled": False, "feed_url": ""}
    finally:
        _set_desktop_update_config(False, "")


def test_update_manifest_exposes_feed_url_when_enabled():
    _set_desktop_update_config(True, "https://openllm.cloud/desktop-updates/")
    try:
        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get("/desktop/update-manifest")
                return resp, await resp.json

        resp, data = asyncio.run(_run())
        assert resp.status_code == 200
        assert data["data"] == {
            "enabled": True,
            "feed_url": "https://openllm.cloud/desktop-updates",
        }
    finally:
        _set_desktop_update_config(False, "")


def _set_download_config(**kwargs) -> None:
    from internal.service.desktop_client_config_service import DesktopClientConfigService

    DesktopClientConfigService().update_config(kwargs)


def test_client_downloads_is_public_and_reads_admin_config():
    _set_download_config(
        download_enabled=True,
        desktop_download_url="https://cdn.example.com/yujianwo-setup-0.1.51.exe",
        desktop_version="0.1.51",
        android_download_url="https://cdn.example.com/yujianwo.apk",
        android_version="0.1.3",
    )
    try:
        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get("/client-downloads")
                return resp, await resp.json

        resp, data = asyncio.run(_run())
        assert resp.status_code == 200
        assert data["code"] == "success"
        assert data["data"]["enabled"] is True
        assert data["data"]["desktop"]["available"] is True
        assert data["data"]["desktop"]["version"] == "0.1.51"
        assert data["data"]["android"]["available"] is True
        assert data["data"]["android"]["url"] == "https://cdn.example.com/yujianwo.apk"
    finally:
        _set_download_config(
            download_enabled=True,
            desktop_download_url="",
            desktop_version="",
            android_download_url="",
            android_version="",
        )


def test_client_downloads_hides_platforms_when_master_switch_off():
    _set_download_config(
        download_enabled=False,
        desktop_download_url="https://cdn.example.com/yujianwo-setup.exe",
    )
    try:
        async def _run():
            async with asgi_app.quart_app.test_client() as client:
                resp = await client.get("/client-downloads")
                return resp, await resp.json

        resp, data = asyncio.run(_run())
        assert resp.status_code == 200
        assert data["data"]["enabled"] is False
        assert data["data"]["desktop"]["available"] is False
    finally:
        _set_download_config(
            download_enabled=True,
            desktop_download_url="",
            desktop_version="",
        )
