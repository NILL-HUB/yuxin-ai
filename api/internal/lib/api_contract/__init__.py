"""API 契约单一权威入口。

- ``scan_routes`` / ``scan_schemas``：源码静态扫描；
- ``build_document``：OpenAPI 文档；
- ``collect_outputs`` / ``run_checks``：生成物与守卫；
- ``build_spec``：运行时 ``/openapi.json`` 使用。

所有调用方（CLI、pytest、运行时端点、死接线审计）都必须走本包，禁止另写路由扫描。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .checks import (
    ALLOWLIST_PATH,
    OPENAPI_PATH,
    ROUTES_DIR,
    ROUTES_INDEX_PATH,
    TS_PATH,
    collect_outputs,
    dump_openapi,
    run_checks,
)
from .openapi_builder import build_document
from .path_matcher import UiCall, extract_ui_calls, find_unmatched_calls, path_matches
from .route_scanner import scan_routes
from .schema_scanner import scan_schemas

__all__ = [
    "ALLOWLIST_PATH",
    "OPENAPI_PATH",
    "ROUTES_DIR",
    "ROUTES_INDEX_PATH",
    "TS_PATH",
    "UiCall",
    "build_document",
    "build_spec",
    "collect_outputs",
    "dump_openapi",
    "extract_ui_calls",
    "find_unmatched_calls",
    "path_matches",
    "run_checks",
    "scan_routes",
    "scan_schemas",
]


def default_api_root() -> Path:
    """当前源码树中的 ``api/`` 目录。"""
    return Path(__file__).resolve().parents[3]


def build_spec(api_root: Path | None = None) -> dict[str, Any]:
    """构建 OpenAPI 文档（运行时端点与 CLI 共用）。"""
    return build_document(api_root or default_api_root())
