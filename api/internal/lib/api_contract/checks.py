"""契约守卫：生成物同步 / 路由注册 / 重复路由 / 前端调用断链。"""
from __future__ import annotations

import ast
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

from .ir import Route, SchemaScanResult
from .markdown_builder import build_index_markdown, build_module_files
from .openapi_builder import build_document
from .path_matcher import UiCall, extract_ui_calls, find_unmatched_calls
from .route_scanner import _load_admin_public_paths, scan_routes
from .schema_scanner import scan_schemas
from .ts_builder import build_contract_ts

OPENAPI_PATH = "docs/api/openapi.yaml"
ROUTES_INDEX_PATH = "docs/api/ROUTES.md"
ROUTES_DIR = "docs/api/routes"
TS_PATH = "ui/src/shared/models/generated/api-contract.ts"
ALLOWLIST_PATH = "api/scripts/api_contract_allowlist.yaml"


def dump_openapi(document: dict[str, Any]) -> str:
    return yaml.safe_dump(
        document,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=120,
    )


def collect_outputs(repo_root: Path) -> tuple[dict[str, str], list[Route], SchemaScanResult]:
    """生成全部产物（相对仓库根的路径 → 文本）。"""
    api_root = repo_root / "api"
    route_result = scan_routes(api_root)
    schemas = scan_schemas(api_root)
    routes = list(route_result.routes)
    document = build_document(api_root, routes=routes, schemas=schemas)
    outputs: dict[str, str] = {
        OPENAPI_PATH: dump_openapi(document),
        ROUTES_INDEX_PATH: build_index_markdown(routes),
        TS_PATH: build_contract_ts(routes, schemas),
    }
    for module, content in build_module_files(routes).items():
        outputs[f"{ROUTES_DIR}/{module}.md"] = content
    return outputs, routes, schemas


def _load_allowlist(repo_root: Path) -> dict[str, Any]:
    path = repo_root / ALLOWLIST_PATH
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _registered_route_modules(repo_root: Path) -> tuple[set[str], list[str]]:
    """从 ``asgi_app.py`` 解析出实际被调用的 register_routes 模块。"""
    path = repo_root / "api" / "app" / "http" / "asgi_app.py"
    errors: list[str] = []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        return set(), [f"无法解析 asgi_app.py：{exc}"]

    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        if not node.module.startswith("app.http."):
            continue
        for alias in node.names:
            if alias.name != "register_routes":
                continue
            module = node.module.rsplit(".", 1)[-1]
            aliases[alias.asname or alias.name] = module
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            module = aliases.get(node.func.id)
            if module:
                called.add(module)
    return called, errors


def _route_bearing_modules(repo_root: Path) -> set[str]:
    modules: set[str] = set()
    route_dir = repo_root / "api" / "app" / "http"
    pattern = re.compile(r"@quart_app\.(get|post|put|patch|delete)\s*\(")
    for path in route_dir.glob("*.py"):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if pattern.search(text):
            modules.add(path.stem)
    return modules


def _allow_dynamic(call: UiCall, allowlist: dict[str, Any]) -> bool:
    entries = allowlist.get("ui_calls") or []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("file") and entry["file"] != call.file:
            continue
        if entry.get("path") and entry["path"] != call.path:
            continue
        if entry.get("raw") and entry["raw"] != call.raw:
            continue
        if entry.get("helper") and entry["helper"] != call.helper:
            continue
        if entry.get("file") or entry.get("path") or entry.get("raw") or entry.get("helper"):
            return True
    return False


def _allow_warning(code: str, key: str, allowlist: dict[str, Any]) -> bool:
    for entry in allowlist.get("warnings") or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("code") != code:
            continue
        target = entry.get("key")
        if target is None or target == key:
            return True
    return False


def run_checks(repo_root: Path, *, strict: bool = False) -> dict[str, Any]:
    outputs, routes, schemas = collect_outputs(repo_root)
    allowlist = _load_allowlist(repo_root)
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    # 1.生成物同步
    stale_files: list[str] = []
    for relative, content in outputs.items():
        path = repo_root / relative
        if not path.is_file():
            stale_files.append(relative)
            continue
        if path.read_text(encoding="utf-8") != content:
            stale_files.append(relative)
    route_pages_dir = repo_root / ROUTES_DIR
    if route_pages_dir.is_dir():
        expected = {path.rsplit("/", 1)[-1] for path in outputs if path.startswith(ROUTES_DIR + "/")}
        for path in route_pages_dir.glob("*.md"):
            if path.name not in expected:
                stale_files.append(path.relative_to(repo_root).as_posix())
    if stale_files:
        errors.append(
            {
                "code": "SPEC_STALE",
                "message": "契约生成物与代码不一致：" + "、".join(stale_files[:8])
                + (" 等" if len(stale_files) > 8 else ""),
                "hint": "运行 python api/scripts/api_contract.py generate",
            }
        )

    # 2.扫描问题
    route_result = scan_routes(repo_root / "api")
    for issue in route_result.issues:
        errors.append(
            {
                "code": issue.code,
                "message": f"{issue.path}: {issue.detail}",
                "hint": "修复语法错误后重新 generate",
            }
        )
    for issue in schemas.issues:
        warnings.append(
            {
                "code": issue.code,
                "message": f"{issue.path}: {issue.detail}",
            }
        )

    # 3.路由文件必须被 asgi_app 注册
    registered, registration_errors = _registered_route_modules(repo_root)
    for detail in registration_errors:
        errors.append({"code": "ROUTE_REGISTRATION_UNREADABLE", "message": detail})
    bearing = _route_bearing_modules(repo_root)
    for module in sorted(bearing - registered):
        errors.append(
            {
                "code": "ROUTE_FILE_UNREGISTERED",
                "message": f"路由文件 app/http/{module}.py 未被 asgi_app.py 注册",
                "hint": "在 asgi_app.py 导入 register_routes 并调用",
            }
        )

    # 4.重复路由
    duplicates: dict[tuple[str, str], list[Route]] = defaultdict(list)
    for route in routes:
        if route.path and not route.unresolved:
            duplicates[(route.method, route.path)].append(route)
    for (method, path), items in sorted(duplicates.items()):
        if len(items) > 1:
            sources = "、".join(f"{item.source}#{item.handler}" for item in items)
            errors.append(
                {
                    "code": "DUPLICATE_ROUTE",
                    "message": f"{method} {path} 被注册 {len(items)} 次：{sources}",
                    "hint": "合并或删除重复路由（后者会覆盖前者）",
                }
            )

    # 5.前端调用断链
    ui_root = repo_root / "ui" / "src"
    resolvable, dynamic_calls = extract_ui_calls(ui_root)
    for call, reason in find_unmatched_calls(routes, resolvable):
        errors.append(
            {
                "code": "UI_CALL_MISSING",
                "message": f"{call.file}:{call.line} {call.method} {call.path} → {reason}",
                "hint": "修正前端路径/方法，或补齐后端路由后重新 generate",
            }
        )
    for call in dynamic_calls:
        if _allow_dynamic(call, allowlist):
            continue
        key = f"{call.file}:{call.method} {call.path or call.raw or call.reason}"
        if _allow_warning("UI_CALL_DYNAMIC", key, allowlist):
            continue
        warnings.append(
            {
                "code": "UI_CALL_DYNAMIC",
                "message": f"{call.file}:{call.line} {call.helper} 的 URL 无法静态解析（{call.reason}）",
                "key": key,
                "hint": "改为模板字符串或登记到 api/scripts/api_contract_allowlist.yaml",
            }
        )

    # 6.契约不完整告警
    admin_public_paths = _load_admin_public_paths(repo_root / "api")
    for route in routes:
        key = f"{route.method} {route.path}"
        if route.params_incomplete and not _allow_warning("PARAMS_INCOMPLETE", key, allowlist):
            warnings.append(
                {
                    "code": "PARAMS_INCOMPLETE",
                    "message": f"{key} 存在动态参数读取，参数清单不完整",
                    "key": key,
                }
            )
        if (
            route.path.startswith("/admin/")
            and route.path not in admin_public_paths
            and route.auth == "public"
            and not _allow_warning("ADMIN_ROUTE_NO_AUTH", key, allowlist)
        ):
            warnings.append(
                {
                    "code": "ADMIN_ROUTE_NO_AUTH",
                    "message": f"{key} 位于 /admin 但未检测到 admin 鉴权解析器",
                    "key": key,
                }
            )

    auth_counts = Counter(route.auth for route in routes)
    stats = {
        "routes": len(routes),
        "unique_paths": len({route.path for route in routes if route.path}),
        "schemas": len(schemas.classes),
        "sse": sum(1 for route in routes if route.sse),
        "params_incomplete": sum(1 for route in routes if route.params_incomplete),
        "response_unknown": sum(1 for route in routes if route.response_unknown),
        "auth": dict(sorted(auth_counts.items())),
        "ui_calls": len(resolvable),
        "ui_calls_dynamic": len(dynamic_calls),
    }
    return {
        "ok": not errors and (not strict or not warnings),
        "errors": errors,
        "warnings": warnings,
        "stats": stats,
    }
