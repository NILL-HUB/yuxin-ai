"""API 契约扫描内核单测（纯 fixture，不读真实仓库）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from internal.lib.api_contract.markdown_builder import build_index_markdown, build_module_markdown
from internal.lib.api_contract.openapi_builder import build_document
from internal.lib.api_contract.path_matcher import (
    extract_ui_calls,
    find_unmatched_calls,
    path_matches,
)
from internal.lib.api_contract.route_scanner import scan_routes
from internal.lib.api_contract.schema_scanner import scan_schemas
from internal.lib.api_contract.ts_builder import build_contract_ts


def _build_api_fixture(tmp_path: Path, routes_source: str, support_source: str = "") -> Path:
    api_root = tmp_path / "api"
    http_dir = api_root / "app" / "http"
    http_dir.mkdir(parents=True)
    (http_dir / "sample_routes.py").write_text(routes_source, encoding="utf-8")
    if support_source:
        (http_dir / "support.py").write_text(support_source, encoding="utf-8")
    return api_root


def test_route_scanner_extracts_contract(tmp_path: Path) -> None:
    api_root = _build_api_fixture(
        tmp_path,
        '''
from quart import request
from app.http.support import _field, _int_arg, _ok, _resolve_account, _sse_response

def register_routes(quart_app):
    @quart_app.get("/things/<uuid:thing_id>")
    async def get_thing(thing_id):
        """获取东西。"""
        account, err = await _resolve_account()
        page = _int_arg("page", 1)
        payload = await request.get_json(force=True) or {}
        name = payload.get("name", "")
        return _ok(ThingResp().dump({}))

    @quart_app.post("/admin/things")
    async def create_thing():
        payload = await request.get_json(force=True) or {}
        return _ok({"id": "1"})

    @quart_app.get("/stream")
    async def stream():
        return _sse_response(iter([]))
''',
        support_source='_ADMIN_PUBLIC_PATHS = frozenset({"/admin/auth/login"})',
    )
    result = scan_routes(api_root)
    assert result.issues == []
    routes = {(route.method, route.path): route for route in result.routes}
    assert set(routes) == {("GET", "/things/{thing_id}"), ("POST", "/admin/things"), ("GET", "/stream")}

    thing = routes[("GET", "/things/{thing_id}")]
    assert thing.auth == "user"
    assert thing.summary == "获取东西"
    assert thing.response_schema == "ThingResp"
    params = {(param.location, param.name): param for param in thing.params}
    assert params[("path", "thing_id")].required is True
    assert params[("query", "page")].type == "integer"
    assert params[("body", "name")].type == "string"
    assert thing.params_incomplete is False

    admin = routes[("POST", "/admin/things")]
    # 管理端全局 RBAC 门禁：handler 无解析器也属于 admin
    assert admin.auth == "admin"
    assert admin.response_keys == ["id"]

    stream = routes[("GET", "/stream")]
    assert stream.sse is True


def test_route_scanner_admin_public_and_dynamic_payload(tmp_path: Path) -> None:
    api_root = _build_api_fixture(
        tmp_path,
        '''
from quart import request

def register_routes(quart_app):
    @quart_app.post("/admin/auth/login")
    async def login():
        return _ok({})

    @quart_app.post("/dynamic")
    async def dynamic():
        payload = await request.get_json(force=True) or {}
        for key in payload:
            pass
        return _ok({})
''',
        support_source='_ADMIN_PUBLIC_PATHS = frozenset({"/admin/auth/login"})',
    )
    result = scan_routes(api_root)
    routes = {route.path: route for route in result.routes}
    assert routes["/admin/auth/login"].auth == "public"
    assert routes["/dynamic"].params_incomplete is True


def test_schema_scanner_handles_marshmallow_and_wtforms(tmp_path: Path) -> None:
    api_root = tmp_path / "api"
    schema_dir = api_root / "internal" / "schema"
    schema_dir.mkdir(parents=True)
    (schema_dir / "sample_schema.py").write_text(
        '''
from marshmallow import Schema, fields
from wtforms import Form, StringField
from wtforms.validators import DataRequired, Length, OneOf

class BaseResp(Schema):
    id = fields.String(required=True)

class ChildResp(BaseResp):
    count = fields.Integer(allow_none=True)
    tags = fields.List(fields.String())
    kind = fields.String()

class CreateReq(Form):
    name = StringField("名称", validators=[DataRequired(), Length(max=20)])
    kind = StringField("类型", validators=[OneOf(["a", "b"])])
''',
        encoding="utf-8",
    )
    result = scan_schemas(api_root)
    assert result.issues == []

    child = result.classes[("sample_schema", "ChildResp")]
    fields = {field.name: field for field in child.fields}
    assert child.kind == "schema"
    assert fields["id"].required is True
    assert fields["count"].nullable is True
    assert fields["tags"].type == "array"
    assert fields["tags"].items == {"type": "string"}

    request_schema = result.classes[("sample_schema", "CreateReq")]
    request_fields = {field.name: field for field in request_schema.fields}
    assert request_schema.kind == "form"
    assert request_fields["name"].required is True
    assert request_fields["name"].max_length == 20
    assert request_fields["name"].description == "名称"
    assert request_fields["kind"].enum == ["a", "b"]


def test_schema_scanner_disambiguates_duplicate_names(tmp_path: Path) -> None:
    api_root = tmp_path / "api"
    schema_dir = api_root / "internal" / "schema"
    schema_dir.mkdir(parents=True)
    for module in ("a_schema", "b_schema"):
        (schema_dir / f"{module}.py").write_text(
            "from marshmallow import Schema, fields\n"
            "class DupResp(Schema):\n"
            "    value = fields.String()\n",
            encoding="utf-8",
        )
    result = scan_schemas(api_root)
    first = result.classes[("a_schema", "DupResp")]
    second = result.classes[("b_schema", "DupResp")]
    assert first.duplicate is True and second.duplicate is True
    assert first.key == "a_schema.DupResp"
    assert second.ts_name == "DupResp_b_schema"


def test_path_matcher_extracts_ts_calls(tmp_path: Path) -> None:
    ui_root = tmp_path / "ui" / "src"
    ui_root.mkdir(parents=True)
    (ui_root / "calls.ts").write_text(
        """
import { get, post, request, ssePost } from '@/shared/utils/request'
export const a = () => get<BaseResponse<X>>('/apps')
export const b = (id: string) => ssePost(`/apps/${id}/chat`, {})
export const c = (suffix: string) => get(`/inbox${suffix}`)
export const d = (url: string) => request(url)
""",
        encoding="utf-8",
    )
    resolvable, dynamic = extract_ui_calls(ui_root)
    paths = {(call.method, call.path) for call in resolvable}
    assert ("GET", "/apps") in paths
    assert ("POST", "/apps/{param}/chat") in paths
    assert ("GET", "/inbox") in paths
    assert len(dynamic) == 1
    assert dynamic[0].helper == "request"

    assert path_matches("/admin/apps/{app_id}", "/admin/apps/123")
    assert not path_matches("/admin/apps/{app_id}", "/admin/apps/123/extra")


def test_builders_share_same_ir(tmp_path: Path) -> None:
    api_root = _build_api_fixture(
        tmp_path,
        '''
from app.http.support import _ok

def register_routes(quart_app):
    @quart_app.get("/things/<uuid:thing_id>")
    async def get_thing(thing_id):
        """获取东西。"""
        return _ok(ThingResp().dump({}))
''',
    )
    schema_dir = api_root / "internal" / "schema"
    schema_dir.mkdir(parents=True)
    (schema_dir / "sample_schema.py").write_text(
        "from marshmallow import Schema, fields\n"
        "class ThingResp(Schema):\n"
        "    id = fields.String(required=True)\n",
        encoding="utf-8",
    )
    route_result = scan_routes(api_root)
    schemas = scan_schemas(api_root)
    document = build_document(api_root, routes=route_result.routes, schemas=schemas)
    assert "/things/{thing_id}" in document["paths"]
    assert "ThingResp" in document["components"]["schemas"]

    ts = build_contract_ts(route_result.routes, schemas)
    assert "export interface ThingResp" in ts
    assert "'GET /things/{thing_id}'" in ts

    index = build_index_markdown(route_result.routes)
    assert "sample_routes" in index
    module_page = build_module_markdown("sample_routes", route_result.routes)
    assert "`/things/{thing_id}`" in module_page
