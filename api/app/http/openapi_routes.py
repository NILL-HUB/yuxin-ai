"""开发环境 API 契约端点：/openapi.json 与 /api-docs（Swagger UI）。

生产默认关闭：仅当 ``DEV_RELOAD`` 为真，或 ``APP_DEBUG`` 未设置/为真时开放。
生成逻辑复用 ``internal.lib.api_contract``（与 CLI、pytest 守卫同一权威）。
"""
from __future__ import annotations

import json
import os

from quart import Response

from app.http import support as _support

_SPEC_CACHE: dict | None = None
_registered = False

_DOCS_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>钰见我 API 文档（开发环境）</title>
  <link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5/swagger-ui.css" />
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="https://unpkg.com/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
  <script>
    window.addEventListener('load', function () {
      window.ui = SwaggerUIBundle({
        url: 'openapi.json',
        dom_id: '#swagger-ui',
        deepLinking: true,
        displayRequestDuration: true,
      });
    });
  </script>
</body>
</html>
"""


def _docs_enabled() -> bool:
    dev_reload = os.getenv("DEV_RELOAD", "").strip().lower() in {"1", "true", "yes", "on"}
    app_debug = os.getenv("APP_DEBUG", "1").strip().lower() not in {"0", "false", "no", "off"}
    return dev_reload or app_debug


def _build_spec_cached() -> dict:
    global _SPEC_CACHE
    if _SPEC_CACHE is None:
        from internal.lib.api_contract import build_spec

        _SPEC_CACHE = build_spec()
    return _SPEC_CACHE


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/openapi.json")
    async def api_openapi_json() -> Response:
        """开发环境全量 OpenAPI 契约（生产默认关闭）。"""
        if not _docs_enabled():
            return _support._err("not_found", "API 文档仅在开发环境开放", 404)
        spec = await _support._to_thread(_build_spec_cached)
        return Response(
            json.dumps(spec, ensure_ascii=False),
            mimetype="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @quart_app.get("/api-docs")
    async def api_swagger_ui() -> Response:
        """Swagger UI（开发环境，CDN 资源）。"""
        if not _docs_enabled():
            return _support._err("not_found", "API 文档仅在开发环境开放", 404)
        return Response(_DOCS_HTML, mimetype="text/html")

    @quart_app.get("/admin/openapi/contract")
    async def admin_openapi_contract() -> Response:
        """管理端全量 API 契约（「API 管理 → 接口契约」页使用）。

        与 dev `/openapi.json` 同源（``internal.lib.api_contract.build_spec``），
        但走管理端 JWT + ``openapi:read`` 权限，生产环境也可用。
        """
        _admin, err = await _support._resolve_admin_permission("openapi:read")
        if err is not None:
            return err
        spec = await _support._to_thread(_build_spec_cached)
        # 与全站管理端接口一致：标准 {code, message, data} 信封（前端 request 层会校验）
        response = _support._json_resp(spec)
        response.headers["Cache-Control"] = "no-store"
        return response
