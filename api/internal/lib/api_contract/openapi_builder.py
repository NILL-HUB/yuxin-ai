"""OpenAPI 3.0.3 文档构建（只消费 IR，不做扫描）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .ir import Param, Route, SchemaClass, SchemaField, SchemaScanResult
from .route_scanner import scan_routes
from .schema_scanner import scan_schemas

_METHOD_ORDER = {"get": 0, "post": 1, "put": 2, "patch": 3, "delete": 4}
_LOCATION_ORDER = {"path": 0, "query": 1, "header": 2, "form": 3, "file": 4, "body": 5}

_ENVELOPE = {
    "type": "object",
    "required": ["code", "message", "data"],
    "properties": {
        "code": {"type": "string", "example": "success", "description": "业务码；失败时非 success"},
        "message": {"type": "string"},
        "data": {},
    },
}
_ERROR_ENVELOPE = {
    "type": "object",
    "required": ["code", "message"],
    "properties": {
        "code": {"type": "string", "description": "错误业务码，如 invalid_param / forbidden"},
        "message": {"type": "string"},
        "data": {},
    },
}


def _ref(key: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{key}"}


def _field_schema(field: SchemaField, registry: SchemaScanResult) -> dict[str, Any]:
    if field.ref:
        target = registry.resolve_ref(field.ref, field.ref_module)
        if target is not None:
            return _ref(target.key)
        return {"type": "object", "x-unresolved-ref": field.ref}
    if field.type == "array":
        items: dict[str, Any]
        raw_items = field.items or {}
        ref_name = raw_items.get("ref")
        if isinstance(ref_name, str) and ref_name:
            target = registry.resolve_ref(ref_name, raw_items.get("ref_module"))
            items = _ref(target.key) if target is not None else {"type": "object"}
        else:
            item_type = raw_items.get("type") or "unknown"
            if item_type == "unknown":
                items = {}
            else:
                items = {"type": item_type}
                if raw_items.get("format"):
                    items["format"] = raw_items["format"]
        schema: dict[str, Any] = {"type": "array", "items": items}
    elif field.type == "unknown":
        schema = {}
        schema["x-type"] = "unknown"
    else:
        schema = {"type": field.type}

    if field.format:
        schema["format"] = field.format
    if field.description:
        schema["description"] = field.description
    if field.enum:
        schema["enum"] = field.enum
    if field.max_length is not None:
        schema["maxLength"] = field.max_length
    if field.minimum is not None:
        schema["minimum"] = field.minimum
    if field.maximum is not None:
        schema["maximum"] = field.maximum
    if field.nullable:
        schema["nullable"] = True
    if field.inferred:
        schema["x-inferred-type"] = True
    return schema


def _class_schema(cls: SchemaClass, registry: SchemaScanResult) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    for field in cls.fields:
        properties[field.name] = _field_schema(field, registry)
        if field.required is True:
            required.append(field.name)
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    schema["x-source"] = cls.source
    schema["x-kind"] = cls.kind
    if cls.partial:
        schema["x-schema-partial"] = True
    return schema


def _param_schema(param: Param) -> dict[str, Any]:
    if param.type == "unknown":
        schema: dict[str, Any] = {}
        schema["x-type"] = "unknown"
    elif param.type == "array":
        items = param.items or {}
        item_type = items.get("type") or "unknown"
        schema = {"type": "array", "items": {} if item_type == "unknown" else {"type": item_type}}
    else:
        schema = {"type": param.type}
    if param.format:
        schema["format"] = param.format
    if param.description:
        schema["description"] = param.description
    if param.enum:
        schema["enum"] = param.enum
    if param.nullable:
        schema["nullable"] = True
    if param.inferred:
        schema["x-inferred-type"] = True
    return schema


def _parameter(param: Param) -> dict[str, Any]:
    parameter: dict[str, Any] = {
        "name": param.name,
        "in": param.location,
        "schema": _param_schema(param),
    }
    if param.required is True:
        parameter["required"] = True
    elif param.location == "path":
        parameter["required"] = True
    else:
        parameter["x-required"] = "unknown"
    return parameter


def _merge_parameters(route: Route) -> list[dict[str, Any]]:
    params: list[Param] = list(route.params)
    if route.auth == "user":
        params.append(
            Param(
                name="account_id",
                location="query",
                type="string",
                format="uuid",
                required=False,
                inferred=True,
                description="显式指定账号；必须与 JWT 的 sub 一致（防冒用）",
            )
        )
        params.append(
            Param(
                name="X-Account-Id",
                location="header",
                type="string",
                format="uuid",
                required=False,
                inferred=True,
                description="account_id 的 header 等价写法",
            )
        )
    merged: dict[tuple[str, str], Param] = {}
    for param in params:
        key = (param.location, param.name)
        if key not in merged:
            merged[key] = param
            continue
        existing = merged[key]
        if existing.type == "unknown" and param.type != "unknown":
            existing.type = param.type
            existing.format = param.format
    ordered = sorted(merged.values(), key=lambda item: (_LOCATION_ORDER.get(item.location, 9), item.name))
    return [_parameter(param) for param in ordered]


def _object_from_params(params: list[Param]) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    for param in params:
        properties[param.name] = _param_schema(param)
        if param.required is True:
            required.append(param.name)
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def _body_content(route: Route, registry: SchemaScanResult) -> dict[str, Any] | None:
    body_params = [param for param in route.params if param.location == "body"]
    form_params = [param for param in route.params if param.location == "form"]
    file_params = [param for param in route.params if param.location == "file"]

    content: dict[str, Any] = {}
    if route.request_schema:
        cls = registry.resolve_ref(route.request_schema, route.request_schema_module)
        if cls is not None:
            media = "application/json" if cls.kind != "form" else "application/x-www-form-urlencoded"
            content[media] = {"schema": _ref(cls.key)}
    if body_params:
        content["application/json"] = {"schema": _object_from_params(body_params)}
    if form_params:
        content["application/x-www-form-urlencoded"] = {"schema": _object_from_params(form_params)}
    if file_params:
        multipart = _object_from_params(form_params)
        for param in file_params:
            multipart["properties"][param.name] = {
                "type": "string",
                "format": "binary",
                **({"description": param.description} if param.description else {}),
            }
            if param.required is True:
                multipart.setdefault("required", []).append(param.name)
        content["multipart/form-data"] = {"schema": multipart}
    return content or None


def _success_response(route: Route, registry: SchemaScanResult) -> dict[str, Any]:
    if route.sse:
        return {
            "description": "SSE 事件流（分帧推送）",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }

    data_schema: dict[str, Any] | None = None
    if route.response_schema:
        cls = registry.resolve_ref(route.response_schema, route.response_schema_module)
        if cls is not None:
            data_schema = _ref(cls.key)
    if data_schema is None and route.response_null:
        data_schema = {"nullable": True, "description": "data 为 null"}
    if data_schema is None and route.response_keys:
        data_schema = {
            "type": "object",
            "properties": {key: {} for key in route.response_keys},
        }

    if data_schema is None:
        schema: dict[str, Any] = _ref("ApiEnvelope")
    else:
        schema = {
            "allOf": [
                _ref("ApiEnvelope"),
                {"type": "object", "properties": {"data": data_schema}},
            ]
        }
    return {
        "description": "成功响应；业务错误同样返回 HTTP 200，需按 code 判断",
        "content": {"application/json": {"schema": schema}},
    }


def build_document(
    api_root: Path,
    *,
    routes: list[Route] | None = None,
    schemas: SchemaScanResult | None = None,
) -> dict[str, Any]:
    route_result = scan_routes(api_root) if routes is None else None
    route_list = routes if routes is not None else list(route_result.routes)
    registry = scan_schemas(api_root) if schemas is None else schemas

    handler_counts: dict[str, int] = {}
    for route in route_list:
        handler_counts[route.handler] = handler_counts.get(route.handler, 0) + 1

    paths: dict[str, dict[str, Any]] = {}
    for route in route_list:
        if route.unresolved or not route.path:
            continue
        operation_id = route.handler if handler_counts.get(route.handler, 0) == 1 else f"{route.module}_{route.handler}"
        operation: dict[str, Any] = {
            "tags": [route.module],
            "operationId": operation_id,
            "summary": route.summary or route.handler,
            "x-auth": route.auth,
            "x-handler": route.handler,
            "x-source": route.source,
        }
        if route.permission:
            operation["x-permission"] = route.permission
        elif route.auth == "admin":
            operation["x-permission-source"] = "global-rbac"
            operation["description"] = (
                "管理端权限由全局 RBAC 门禁按路径映射"
                "（app/http/support.py::_admin_route_permission）统一校验。"
            )
        if route.sse:
            operation["x-sse"] = True
        if route.params_incomplete:
            operation["x-params-incomplete"] = True
        if route.response_unknown:
            operation["x-response-incomplete"] = True
        if route.auth == "user":
            operation["security"] = [{"bearerAuth": []}]
        elif route.auth == "admin":
            operation["security"] = [{"adminBearerAuth": []}]

        parameters = _merge_parameters(route)
        if parameters:
            operation["parameters"] = parameters
        body = _body_content(route, registry)
        if body:
            operation["requestBody"] = {"content": body}
        operation["responses"] = {
            "200": _success_response(route, registry),
            "default": {
                "description": "业务错误（HTTP 200，code != success）",
                "content": {"application/json": {"schema": _ref("ErrorEnvelope")}},
            },
        }
        paths.setdefault(route.path, {})[route.method.lower()] = operation

    ordered_paths: dict[str, Any] = {}
    for path in sorted(paths):
        methods = paths[path]
        ordered_paths[path] = {
            method: methods[method]
            for method in sorted(methods, key=lambda item: (_METHOD_ORDER.get(item, 9), item))
        }

    components: dict[str, Any] = {
        "ApiEnvelope": _ENVELOPE,
        "ErrorEnvelope": _ERROR_ENVELOPE,
    }
    for cls in sorted(registry.classes.values(), key=lambda item: item.key):
        components[cls.key] = _class_schema(cls, registry)

    modules = sorted({route.module for route in route_list})
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "钰见我 API",
            "version": "0.0.0",
            "description": (
                "由 api/scripts/api_contract.py 从源码静态扫描生成，**禁止手改**。\n"
                "重新生成：`python api/scripts/api_contract.py generate`。\n"
                "校验：`python api/scripts/api_contract.py check`。\n\n"
                "约定：\n"
                "- 成功响应统一为 `{code, message, data}`；业务错误同样返回 HTTP 200，需按 `code` 判断。\n"
                "- `x-auth` 标注鉴权类型：user（用户 JWT）/ admin（管理 JWT）/ public / a2a。\n"
                "- `x-inferred-type` 表示类型由代码用法推断；`x-required: unknown` 表示代码无法确定必填性。\n"
                "- `x-params-incomplete` 表示 handler 存在动态读取，参数清单不完整。"
            ),
        },
        "servers": [{"url": "/"}],
        "tags": [{"name": module} for module in modules],
        "paths": ordered_paths,
        "components": {
            "schemas": components,
            "securitySchemes": {
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                    "description": "用户端 JWT（Authorization: Bearer <token>）",
                },
                "adminBearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                    "description": "管理端 JWT（Authorization: Bearer <token>）",
                },
            },
        },
    }
