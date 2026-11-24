"""路由静态扫描：从 ``app/http/*.py`` 提取 METHOD/path/鉴权/参数/响应契约。

只解析 AST，不导入 Quart 应用、不连接数据库。所有 763 个端点均以
``@quart_app.<verb>("<path>")`` 注册（实测无其他注册形式），因此源码即契约来源。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from .ir import Param, Route, RouteScanResult, ScanIssue

_VERBS = {"get", "post", "put", "patch", "delete"}
_PATH_PARAM_RE = re.compile(r"<(?:(uuid|string|int|path):)?([A-Za-z_][A-Za-z0-9_]*)>")
_RESPONSE_SCHEMA_SUFFIXES = ("Resp", "Schema")
_REQUEST_SCHEMA_SUFFIX = "Req"

_ADMIN_RESOLVERS = {
    "_resolve_admin_operator",
    "_resolve_admin_permission",
    "_resolve_admin_account",
    "_resolve_admin_ai_account",
}
_USER_RESOLVERS = {"_resolve_account", "_resolve_webapp_actor"}


def _call_name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _is_get_json_call(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Call) and _call_name(node) == "get_json"


def _contains_get_json(node: ast.AST) -> bool:
    return any(isinstance(child, ast.Call) and _is_get_json_call(child) for child in ast.walk(node))


def _body_vars(handler: ast.AST) -> set[str]:
    """被赋值为 ``request.get_json(...)`` 结果的局部变量。"""
    names: set[str] = set()
    for node in ast.walk(handler):
        if isinstance(node, ast.Assign):
            if not _contains_get_json(node.value):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if _contains_get_json(node.value) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
        elif isinstance(node, ast.NamedExpr):
            if _contains_get_json(node.value) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
    return names


def _script_imports(handler: ast.AST) -> dict[str, str]:
    """本地名 → schema 模块短名（含函数内局部 import）。"""
    imports: dict[str, str] = {}
    for node in ast.walk(handler):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        if "schema" not in node.module and "paginator" not in node.module:
            continue
        module = node.module.rsplit(".", 1)[-1]
        for alias in node.names:
            imports[alias.asname or alias.name] = module
    return imports


def _parse_path(raw_path: str) -> tuple[str, list[Param]]:
    params: list[Param] = []

    def replace(match: re.Match[str]) -> str:
        converter = match.group(1) or "string"
        name = match.group(2)
        if converter == "uuid":
            param_type, param_format = "string", "uuid"
        elif converter == "int":
            param_type, param_format = "integer", None
        else:
            param_type, param_format = "string", None
        params.append(
            Param(
                name=name,
                location="path",
                type=param_type,
                format=param_format,
                required=True,
                inferred=False,
            )
        )
        return "{" + name + "}"

    return _PATH_PARAM_RE.sub(replace, raw_path), params


def _first_line(docstring: str | None) -> str:
    if not docstring:
        return ""
    for line in docstring.strip().splitlines():
        line = line.strip()
        if line:
            return line.rstrip("。")
    return ""


def _literal_type(node: ast.AST | None) -> tuple[str, str | None, bool]:
    """从字面量/类型转换推断 (type, format, inferred)。"""
    if node is None:
        return "unknown", None, False
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool):
            return "boolean", None, True
        if isinstance(value, str):
            return "string", None, True
        if isinstance(value, int):
            return "integer", None, True
        if isinstance(value, float):
            return "number", None, True
        if value is None:
            return "unknown", None, False
        return "unknown", None, False
    if isinstance(node, ast.BoolOp):
        for value in node.values:
            typ, fmt, inferred = _literal_type(value)
            if typ != "unknown":
                return typ, fmt, inferred
        return "unknown", None, False
    if isinstance(node, ast.Compare):
        # request.args.get("x") in ("true", "1") → boolean
        if any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
            for comparator in node.comparators:
                if isinstance(comparator, (ast.Tuple, ast.List)) and all(
                    isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                    for elt in comparator.elts
                ):
                    return "boolean", None, True
        return "unknown", None, False
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return "boolean", None, True
    if isinstance(node, ast.IfExp):
        body_type = _literal_type(node.body)
        else_type = _literal_type(node.orelse)
        if body_type[0] == else_type[0] != "unknown":
            return body_type
        return "unknown", None, False
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if name in {"str"}:
            return "string", None, True
        if name in {"int"}:
            return "integer", None, True
        if name in {"float"}:
            return "number", None, True
        if name in {"bool"}:
            return "boolean", None, True
        if name in {"list"}:
            return "array", None, True
        if name in {"dict"}:
            return "object", None, True
        if isinstance(node.func, ast.Attribute) and node.func.attr in {
            "strip",
            "lower",
            "upper",
            "replace",
            "format",
            "lstrip",
            "rstrip",
        }:
            return "string", None, True
        if isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            # payload.get("x", default) / request.args.get(...) 的第二个参数
            if len(node.args) > 1:
                return _literal_type(node.args[1])
            return "unknown", None, False
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"split", "splitlines"}:
            return "array", None, True
    return "unknown", None, False


def _merge_param(params: list[Param], incoming: Param) -> None:
    for existing in params:
        if existing.location == incoming.location and existing.name == incoming.name:
            if existing.type == "unknown" and incoming.type != "unknown":
                existing.type = incoming.type
                existing.format = incoming.format
            existing.inferred = existing.inferred or incoming.inferred
            if incoming.required is True:
                existing.required = True
            elif incoming.required is False and existing.required is None:
                existing.required = False
            if incoming.description and not existing.description:
                existing.description = incoming.description
            if incoming.enum and not existing.enum:
                existing.enum = incoming.enum
            if incoming.items and not existing.items:
                existing.items = incoming.items
            existing.nullable = existing.nullable or incoming.nullable
            return
    params.append(incoming)


def _base_location(base: ast.AST, body_vars: set[str]) -> str | None:
    if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name) and base.value.id == "request":
        return {"args": "query", "form": "form", "files": "file"}.get(base.attr)
    if isinstance(base, ast.Name) and base.id in body_vars:
        return "body"
    if _is_get_json_call(base):
        return "body"
    return None


def _detect_dynamic_payload(handler: ast.AST, body_vars: set[str]) -> bool:
    if not body_vars:
        return False
    for node in ast.walk(handler):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id in body_vars and node.func.attr in {
                    "get",
                    "pop",
                    "setdefault",
                    "keys",
                    "items",
                    "values",
                }:
                    if node.func.attr != "get" or not node.args or _const_str(node.args[0]) is None:
                        return True
            if _call_name(node) in {"dict"} and node.args:
                if isinstance(node.args[0], ast.Name) and node.args[0].id in body_vars:
                    return True
        if isinstance(node, (ast.For, ast.AsyncFor)):
            if isinstance(node.iter, ast.Name) and node.iter.id in body_vars:
                return True
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg is None and isinstance(keyword.value, ast.Name) and keyword.value.id in body_vars:
                    return True
    return False


def _auth(calls: list[ast.Call]) -> tuple[str, str | None]:
    permission: str | None = None
    is_admin = False
    is_user = False
    for call in calls:
        name = _call_name(call)
        if name == "_resolve_admin_permission":
            is_admin = True
            if call.args:
                code = _const_str(call.args[0])
                if code:
                    permission = code
        elif name in _ADMIN_RESOLVERS:
            is_admin = True
        elif name in _USER_RESOLVERS:
            is_user = True
    if is_admin:
        return "admin", permission
    if is_user:
        return "user", None
    return "public", None


def _resolve_response(
    expr: ast.AST | None,
    assigns: dict[str, ast.AST],
    depth: int = 0,
) -> tuple[str, object]:
    """解析成功响应表达式 → ("schema", name) / ("dict", [keys]) / ("null", None) / ("unknown", None)。"""
    if expr is None or depth > 4:
        return "unknown", None
    if isinstance(expr, ast.Constant) and expr.value is None:
        return "null", None
    if isinstance(expr, ast.Dict):
        keys = [key.value for key in expr.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)]
        return "dict", keys
    if isinstance(expr, ast.Name):
        if expr.id in assigns:
            return _resolve_response(assigns[expr.id], assigns, depth + 1)
        return "unknown", None
    if isinstance(expr, ast.Call):
        func = expr.func
        if isinstance(func, ast.Attribute) and func.attr == "dump":
            return _resolve_response(func.value, assigns, depth + 1)
        name = _call_name(expr)
        if name and name.endswith(_RESPONSE_SCHEMA_SUFFIXES):
            return "schema", name
        if name == "dict":
            keys = [keyword.arg for keyword in expr.keywords if keyword.arg]
            return "dict", keys
    return "unknown", None


def _success_response_calls(handler: ast.AST) -> tuple[set[str], set[str], bool, bool]:
    """返回 (schema 名集合, 字面量键集合, 是否检测到成功响应, data 是否明确为 null)。"""
    assigns: dict[str, ast.AST] = {}
    for node in ast.walk(handler):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigns[target.id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            assigns[node.target.id] = node.value

    schemas: set[str] = set()
    keys: set[str] = set()
    found = False
    has_null = False
    for call in (node for node in ast.walk(handler) if isinstance(node, ast.Call)):
        name = _call_name(call)
        if name not in {"_ok", "_ok_msg", "_json_resp"}:
            continue
        if name == "_json_resp":
            code_node = next((kw.value for kw in call.keywords if kw.arg == "code"), None)
            code = _const_str(code_node) if code_node is not None else "success"
            if code not in {"success", None}:
                continue
            data_node = next((kw.value for kw in call.keywords if kw.arg == "data"), None)
        else:
            data_node = call.args[0] if call.args else None
        found = True
        if name == "_ok_msg":
            has_null = True
            continue
        kind, payload = _resolve_response(data_node, assigns)
        if kind == "schema" and isinstance(payload, str):
            schemas.add(payload)
        elif kind == "dict" and isinstance(payload, list):
            keys.update(str(key) for key in payload)
        elif kind == "null":
            has_null = True
    return schemas, keys, found, has_null


def _nested_helper_locations(handler: ast.AST) -> tuple[dict[str, tuple[str, str]], set[int]]:
    """识别 handler 内「按参数名读取 request.args/form/files」的局部 helper。

    返回 (helper 名 → (location, 推断类型), helper 内 Call 节点 id 集合)。
    例：``_int_param("page", 1)`` 内部是 ``request.args.get(name)``，应把 page 记为
    query integer，而不是因为 key 是变量而把整个端点标成参数不完整。
    """
    helpers: dict[str, tuple[str, str]] = {}
    nested_call_ids: set[int] = set()
    for node in ast.walk(handler):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node is handler:
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                nested_call_ids.add(id(child))
        args = getattr(node.args, "args", [])
        if not args:
            continue
        first_arg = args[0].arg
        location: str | None = None
        for child in ast.walk(node):
            if not isinstance(child, ast.Call) or _call_name(child) not in {"get", "getlist"}:
                continue
            func = child.func
            if not isinstance(func, ast.Attribute):
                continue
            base = func.value
            if not (isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name) and base.value.id == "request"):
                continue
            if not child.args or not (isinstance(child.args[0], ast.Name) and child.args[0].id == first_arg):
                continue
            location = {"args": "query", "form": "form", "files": "file"}.get(base.attr)
            if location:
                break
        if location:
            inferred_type = "integer" if "int" in node.name.lower() else "unknown"
            helpers[node.name] = (location, inferred_type)
    return helpers, nested_call_ids


def _scan_handler(
    handler: ast.AST,
    *,
    method: str,
    raw_path: str,
    module: str,
    source: str,
    admin_public_paths: set[str],
) -> Route:
    path, path_params = _parse_path(raw_path)
    body_vars = _body_vars(handler)
    all_calls = [node for node in ast.walk(handler) if isinstance(node, ast.Call)]
    helper_locations, nested_call_ids = _nested_helper_locations(handler)
    calls = [call for call in all_calls if id(call) not in nested_call_ids]
    params: list[Param] = list(path_params)
    incomplete = False

    # 0.局部 helper（如 _int_param("page", 1)）按调用点还原参数
    for call in calls:
        helper = helper_locations.get(_call_name(call) or "")
        if helper is None:
            continue
        location, inferred_type = helper
        key = _const_str(call.args[0]) if call.args else None
        if key is None:
            incomplete = True
            continue
        _merge_param(
            params,
            Param(
                name=key,
                location=location,
                type=inferred_type,
                required=None,
                inferred=True,
            ),
        )

    # 1.query / form / file / body 参数
    for call in calls:
        name = _call_name(call)
        if name in {"get", "getlist"} and isinstance(call.func, ast.Attribute):
            location = _base_location(call.func.value, body_vars)
            if location is None:
                continue
            key = _const_str(call.args[0]) if call.args else None
            if key is None:
                incomplete = True
                continue
            default_node = call.args[1] if len(call.args) > 1 else None
            param_type, param_format, inferred = _literal_type(default_node)
            _merge_param(
                params,
                Param(
                    name=key,
                    location=location,
                    type=param_type,
                    format=param_format,
                    required=None,
                    inferred=inferred,
                ),
            )
        elif name == "_int_arg" and call.args:
            key = _const_str(call.args[0])
            if key:
                _merge_param(
                    params,
                    Param(
                        name=key,
                        location="query",
                        type="integer",
                        required=None,
                        inferred=True,
                    ),
                )

    # 2.`_field(...)` 可提供更准确的类型（默认值 / 布尔比较）
    for call in calls:
        if _call_name(call) != "_field" or not call.args:
            continue
        inner = call.args[0]
        default_node = call.args[1] if len(call.args) > 1 else None
        nested_get = None
        for child in ast.walk(inner):
            if isinstance(child, ast.Call) and _call_name(child) == "get" and isinstance(child.func, ast.Attribute):
                if _base_location(child.func.value, body_vars) is not None:
                    nested_get = child
                    break
        if nested_get is None or not nested_get.args:
            continue
        key = _const_str(nested_get.args[0])
        location = _base_location(nested_get.func.value, body_vars)
        if not key or not location:
            continue
        param_type, param_format, inferred = _literal_type(inner)
        if param_type == "unknown":
            param_type, param_format, inferred = _literal_type(default_node)
        if param_type != "unknown":
            _merge_param(
                params,
                Param(
                    name=key,
                    location=location,
                    type=param_type,
                    format=param_format,
                    required=None,
                    inferred=inferred,
                ),
            )

    # 3.body 下标访问 payload["x"]
    for node in ast.walk(handler):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id in body_vars:
            key = _const_str(node.slice)
            if key:
                _merge_param(
                    params,
                    Param(name=key, location="body", type="unknown", required=None, inferred=True),
                )

    if _detect_dynamic_payload(handler, body_vars):
        incomplete = True

    # 4.鉴权：/admin/* 由 asgi_app._enforce_admin_rbac 全局门禁统一校验，
    # 即使 handler 内没有解析器也属于管理端（与运行时行为一致）。
    auth, permission = _auth(all_calls)
    if path.startswith("/admin/") and path not in admin_public_paths:
        auth = "admin"
    if auth == "public" and path.startswith("/a2a"):
        auth = "a2a"

    # 5.响应契约
    schemas, response_keys, response_found, response_null = _success_response_calls(handler)
    response_schema = next(iter(schemas)) if len(schemas) == 1 else None
    response_unknown = not response_found or len(schemas) > 1

    # 6.请求模型
    imports = _script_imports(handler)
    req_names = sorted(
        {
            _call_name(call)
            for call in all_calls
            if (_call_name(call) or "").endswith(_REQUEST_SCHEMA_SUFFIX)
        }
    )
    request_schema = req_names[0] if len(req_names) == 1 else None
    request_schema_module = imports.get(request_schema) if request_schema else None

    # 7.SSE
    sse = any(
        _call_name(call) in {"_sse_response", "stream_with_context"}
        or any(isinstance(arg, ast.Constant) and arg.value == "text/event-stream" for arg in call.args)
        or any(
            keyword.arg == "mimetype"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value == "text/event-stream"
            for keyword in call.keywords
        )
        for call in all_calls
    )

    route = Route(
        method=method,
        path=path,
        handler=getattr(handler, "name", ""),
        module=module,
        source=source,
        summary=_first_line(ast.get_docstring(handler) if isinstance(handler, (ast.FunctionDef, ast.AsyncFunctionDef)) else None),
        auth=auth,
        permission=permission,
        params=params,
        request_schema=request_schema,
        request_schema_module=request_schema_module,
        response_schema=response_schema,
        response_schema_module=imports.get(response_schema) if response_schema else None,
        response_keys=sorted(response_keys),
        response_null=response_null and not schemas and not response_keys,
        sse=sse,
        params_incomplete=incomplete,
        response_unknown=response_unknown,
    )
    return route


def _load_admin_public_paths(api_root: Path) -> set[str]:
    """从 ``support.py`` 静态读取管理端公开路径（单一权威常量 ``_ADMIN_PUBLIC_PATHS``）。"""
    path = api_root / "app" / "http" / "support.py"
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return set()
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or target.id != "_ADMIN_PUBLIC_PATHS":
            continue
        value_node = node.value
        if isinstance(value_node, ast.Call) and value_node.args:
            value_node = value_node.args[0]
        try:
            values = ast.literal_eval(value_node)
        except (ValueError, SyntaxError):
            continue
        if isinstance(values, (set, frozenset, list, tuple)):
            return {str(value) for value in values}
    return set()


def _route_decorator(decorator: ast.AST) -> tuple[str, str] | None:
    if not isinstance(decorator, ast.Call):
        return None
    func = decorator.func
    if not isinstance(func, ast.Attribute):
        return None
    if not isinstance(func.value, ast.Name) or func.value.id != "quart_app":
        return None
    if func.attr not in _VERBS:
        return None
    path = _const_str(decorator.args[0]) if decorator.args else None
    if path is None:
        return func.attr.upper(), ""
    return func.attr.upper(), path


def _iter_route_handlers(tree: ast.AST):
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            parsed = _route_decorator(decorator)
            if parsed is not None:
                yield node, parsed[0], parsed[1]


def scan_routes(api_root: Path) -> RouteScanResult:
    """扫描 ``app/http/*.py`` 中的全部 Quart 路由。"""
    routes: list[Route] = []
    issues: list[ScanIssue] = []
    admin_public_paths = _load_admin_public_paths(api_root)
    route_dir = api_root / "app" / "http"
    for path in sorted(route_dir.glob("*.py")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            issues.append(ScanIssue(code="ROUTE_READ_ERROR", path=str(path), detail=str(exc)))
            continue
        if "@quart_app." not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            issues.append(ScanIssue(code="ROUTE_PARSE_ERROR", path=str(path), detail=str(exc)))
            continue
        module = path.stem
        source = path.relative_to(api_root).as_posix()
        for handler, method, raw_path in _iter_route_handlers(tree):
            if not raw_path:
                routes.append(
                    Route(
                        method=method,
                        path="",
                        handler=getattr(handler, "name", ""),
                        module=module,
                        source=source,
                        unresolved=True,
                    )
                )
                continue
            routes.append(
                _scan_handler(
                    handler,
                    method=method,
                    raw_path=raw_path,
                    module=module,
                    source=source,
                    admin_public_paths=admin_public_paths,
                )
            )
    routes.sort(key=lambda route: (route.path, route.method, route.module, route.handler))
    return RouteScanResult(routes=routes, issues=issues)
