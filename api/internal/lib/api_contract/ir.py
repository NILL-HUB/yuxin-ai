"""API 契约中间表示（IR）。

纯数据结构，不含任何扫描/渲染逻辑。路由扫描器与 schema 扫描器产出这些对象，
OpenAPI / Markdown / TypeScript 三个渲染器只消费它们，确保三份产物同源。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

Json = dict[str, Any]


@dataclass
class ScanIssue:
    """扫描期问题（语法错误、无法解析的路由等）。"""

    code: str
    path: str
    detail: str


@dataclass
class Param:
    """路由参数（path/query/header/form/file/body）。"""

    name: str
    location: str
    type: str = "unknown"
    format: str | None = None
    required: bool | None = None
    inferred: bool = True
    description: str = ""
    enum: list[Any] | None = None
    max_length: int | None = None
    minimum: float | int | None = None
    maximum: float | int | None = None
    nullable: bool = False
    # 数组元素（仅 type == "array" 时使用）
    items: Json | None = None


@dataclass
class Route:
    """单个 METHOD + path 的运行时契约。"""

    method: str
    path: str
    handler: str
    module: str
    source: str
    summary: str = ""
    auth: str = "public"  # user | admin | public | a2a
    permission: str | None = None
    params: list[Param] = field(default_factory=list)
    # 请求模型（WTForms Form / marshmallow Schema，类名 + 模块）
    request_schema: str | None = None
    request_schema_module: str | None = None
    request_schema_kind: str | None = None  # schema | form
    # 成功响应 data 的 schema
    response_schema: str | None = None
    response_schema_module: str | None = None
    # 成功响应为字面量 dict 时的顶层键
    response_keys: list[str] = field(default_factory=list)
    # 成功响应 data 明确为 null（_ok_msg / _ok(None)）
    response_null: bool = False
    sse: bool = False
    # 参数无法静态穷举（payload.get(变量) / **payload / for k in payload 等）
    params_incomplete: bool = False
    # 成功响应无法解析出 schema / 字面量键
    response_unknown: bool = False
    # 路由装饰器 path 不是字面量，无法进入 spec
    unresolved: bool = False


@dataclass
class SchemaField:
    """schema 类中的一个字段。"""

    name: str
    type: str = "unknown"
    format: str | None = None
    required: bool | None = None
    description: str = ""
    enum: list[Any] | None = None
    max_length: int | None = None
    minimum: float | int | None = None
    maximum: float | int | None = None
    nullable: bool = False
    inferred: bool = False
    # 嵌套引用（marshmallow Nested / List(Nested)）
    ref: str | None = None
    ref_module: str | None = None
    items: Json | None = None


@dataclass
class SchemaClass:
    """一个可复用的请求/响应结构。"""

    name: str
    module: str
    source: str
    kind: str = "unknown"  # schema | form | unknown
    fields: list[SchemaField] = field(default_factory=list)
    bases: list[str] = field(default_factory=list)
    partial: bool = False  # 含 pre_dump/post_dump 等运行期字段
    duplicate: bool = False
    key: str = ""  # OpenAPI components 键（重名时 module.name）
    ts_name: str = ""  # TS 接口名（重名时 name_module）


@dataclass
class RouteScanResult:
    routes: list[Route]
    issues: list[ScanIssue]


@dataclass
class SchemaScanResult:
    classes: dict[tuple[str, str], SchemaClass]
    by_name: dict[str, list[SchemaClass]]
    issues: list[ScanIssue]

    def resolve_ref(self, name: str, module: str | None = None) -> SchemaClass | None:
        """按「同模块优先，其次全局唯一」解析类引用；歧义返回 None。"""
        if module:
            hit = self.classes.get((module, name))
            if hit is not None:
                return hit
        candidates = self.by_name.get(name) or []
        if len(candidates) == 1:
            return candidates[0]
        return None
