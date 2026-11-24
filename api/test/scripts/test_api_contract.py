"""API 契约防漂移守卫（对真实仓库运行）。

失败时的修复动作只有一个：``python api/scripts/api_contract.py generate``，
然后按提示修掉真实断链（未注册路由/重复路由/前端调用不存在）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = API_ROOT.parent
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from internal.lib.api_contract import run_checks  # noqa: E402


def _format(items: list[dict[str, str]]) -> str:
    return "\n".join(
        f"[{item.get('code')}] {item.get('message')}" + (f" → {item['hint']}" if item.get("hint") else "")
        for item in items
    )


def test_api_contract_outputs_in_sync_and_linked() -> None:
    result = run_checks(REPO_ROOT)
    assert result["errors"] == [], (
        "API 契约守卫失败：\n"
        + _format(result["errors"])
        + "\n修复：python api/scripts/api_contract.py generate"
    )
    assert result["stats"]["routes"] > 0
    assert result["stats"]["schemas"] > 0


def test_runtime_docs_gate(monkeypatch) -> None:
    from app.http import openapi_routes

    monkeypatch.setenv("APP_DEBUG", "0")
    monkeypatch.setenv("DEV_RELOAD", "0")
    assert openapi_routes._docs_enabled() is False

    monkeypatch.setenv("DEV_RELOAD", "1")
    assert openapi_routes._docs_enabled() is True

    monkeypatch.setenv("DEV_RELOAD", "0")
    monkeypatch.delenv("APP_DEBUG", raising=False)
    # 未显式关闭 APP_DEBUG 时按开发环境处理（生产 compose 显式 APP_DEBUG=0）
    assert openapi_routes._docs_enabled() is True


def test_runtime_spec_builds() -> None:
    from app.http.openapi_routes import _build_spec_cached

    spec = _build_spec_cached()
    assert len(spec["paths"]) > 600
    assert "/openapi.json" in spec["paths"]


@pytest.mark.asyncio
async def test_admin_contract_endpoint_serves_spec(monkeypatch) -> None:
    from quart import Quart

    from app.http import openapi_routes

    async def _allow(_permission=None):
        return {"id": "test-admin"}, None

    monkeypatch.setattr(openapi_routes._support, "_resolve_admin_permission", _allow)
    openapi_routes._registered = False
    app = Quart("contract-admin-test")
    openapi_routes.register_routes(app)
    client = app.test_client()

    response = await client.get("/admin/openapi/contract")
    assert response.status_code == 200
    body = await response.get_json()
    assert body["code"] == "success"
    data = body["data"]
    assert len(data["paths"]) > 600
    assert "/admin/openapi/contract" in data["paths"]
