"""面向人读与模型 grep 的路由索引（Markdown）构建。"""
from __future__ import annotations

from collections import Counter

from .ir import Route

_TYPE_SHORT = {
    "string": "str",
    "integer": "int",
    "number": "num",
    "boolean": "bool",
    "array": "arr",
    "object": "obj",
    "unknown": "?",
}

_HEADER_NOTE = (
    "> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。\n"
    "> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。\n"
    ">\n"
    "> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。\n"
    "> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。\n"
    "> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。"
)


def _escape_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ").strip()


def _auth_text(route: Route) -> str:
    if route.auth == "admin":
        return f"admin({route.permission})" if route.permission else "admin(rbac)"
    return route.auth


def _param_summary(route: Route) -> str:
    parts: list[str] = []
    for location in ("path", "query", "header", "form", "file", "body"):
        params = [param for param in route.params if param.location == location]
        if not params:
            continue
        rendered = []
        for param in params:
            type_text = _TYPE_SHORT.get(param.type, param.type)
            suffix = "!" if param.required is True else ""
            rendered.append(f"{param.name}:{type_text}{suffix}")
        parts.append(f"{location}(" + ", ".join(rendered) + ")")
    if route.request_schema:
        parts.append(f"schema={route.request_schema}")
    if route.params_incomplete:
        parts.append("+dynamic")
    return "; ".join(parts) if parts else "—"


def _response_summary(route: Route) -> str:
    if route.sse:
        return "SSE"
    if route.response_schema:
        return route.response_schema
    if route.response_keys:
        return "{" + ", ".join(route.response_keys) + "}"
    if route.response_null:
        return "null"
    return "unknown"


def _route_row(route: Route) -> str:
    return (
        f"| {route.method} | `{route.path}` | {_auth_text(route)} | "
        f"{_escape_cell(_param_summary(route))} | {_escape_cell(_response_summary(route))} | "
        f"{_escape_cell(route.summary or '—')} |"
    )


def build_module_markdown(module: str, routes: list[Route]) -> str:
    routes = sorted(routes, key=lambda item: (item.path, item.method))
    source = routes[0].source if routes else ""
    auth_counts = Counter(_auth_text(route) for route in routes).most_common()
    lines = [
        f"# {module} 路由",
        "",
        _HEADER_NOTE,
        "",
        f"- 源码：`{source}`",
        f"- 路由数：{len(routes)}",
        "- 鉴权分布：" + ("、".join(f"{name} {count}" for name, count in auth_counts) or "—"),
        "",
        "| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |",
        "|---|---|---|---|---|---|",
    ]
    lines.extend(_route_row(route) for route in routes)
    lines.append("")
    return "\n".join(lines)


def build_index_markdown(routes: list[Route]) -> str:
    by_module: dict[str, list[Route]] = {}
    for route in routes:
        by_module.setdefault(route.module, []).append(route)

    auth_counts = Counter(_auth_text(route) for route in routes).most_common()
    unique_paths = len({route.path for route in routes if route.path})
    lines = [
        "# API 路由索引（自动生成）",
        "",
        _HEADER_NOTE,
        "",
        "## 总览",
        "",
        f"- 路由总数：{len(routes)}",
        f"- 唯一路径：{unique_paths}",
        "- 鉴权分布：" + ("、".join(f"{name} {count}" for name, count in auth_counts) or "—"),
        f"- SSE 路由：{sum(1 for route in routes if route.sse)}",
        f"- 参数不完整（动态读取）：{sum(1 for route in routes if route.params_incomplete)}",
        f"- 响应未知：{sum(1 for route in routes if route.response_unknown)}",
        "",
        "## 模块",
        "",
        "| 模块 | 路由数 | 鉴权分布 |",
        "|---|---|---|",
    ]
    for module in sorted(by_module):
        module_routes = by_module[module]
        counts = Counter(_auth_text(route) for route in module_routes).most_common()
        counts_text = "、".join(f"{name} {count}" for name, count in counts)
        lines.append(f"| [{module}](routes/{module}.md) | {len(module_routes)} | {counts_text} |")
    lines.append("")
    return "\n".join(lines)


def build_module_files(routes: list[Route]) -> dict[str, str]:
    by_module: dict[str, list[Route]] = {}
    for route in routes:
        by_module.setdefault(route.module, []).append(route)
    return {
        module: build_module_markdown(module, module_routes)
        for module, module_routes in sorted(by_module.items())
    }
