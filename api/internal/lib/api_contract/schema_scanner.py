"""Schema 静态扫描：从 ``internal/schema/*.py`` 与 ``pkg/paginator`` 提取字段契约。

只解析 AST，不导入模块，不执行任何项目代码。精度优先：
- 声明的类型/必填/枚举照实输出；
- 无法确定的类型标 ``unknown``，不猜测。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from .ir import SchemaClass, SchemaField, SchemaScanResult, ScanIssue, Json

# marshmallow 字段 → JSON Schema 类型
_MARSHMALLOW_TYPES: dict[str, tuple[str, str | None]] = {
    "Str": ("string", None),
    "String": ("string", None),
    "Integer": ("integer", None),
    "Int": ("integer", None),
    "Float": ("number", None),
    "Decimal": ("number", None),
    "Boolean": ("boolean", None),
    "Bool": ("boolean", None),
    "UUID": ("string", "uuid"),
    "DateTime": ("string", "date-time"),
    "Date": ("string", "date"),
    "Time": ("string", "time"),
    "Email": ("string", "email"),
    "Url": ("string", "uri"),
    "URL": ("string", "uri"),
    "Dict": ("object", None),
    "Raw": ("unknown", None),
    "Method": ("unknown", None),
    "Function": ("unknown", None),
    "Number": ("number", None),
}

# WTForms 字段 → JSON Schema 类型
_WTFORM_TYPES: dict[str, tuple[str, str | None]] = {
    "StringField": ("string", None),
    "TextAreaField": ("string", None),
    "HiddenField": ("string", None),
    "PasswordField": ("string", "password"),
    "IntegerField": ("integer", None),
    "FloatField": ("number", None),
    "DecimalField": ("number", None),
    "BooleanField": ("boolean", None),
    "SelectField": ("string", None),
    "RadioField": ("string", None),
    "SelectMultipleField": ("array", None),
    "FileField": ("string", "binary"),
    "DateTimeField": ("string", "date-time"),
    "DateField": ("string", "date"),
}

_CUSTOM_FIELD_TYPES: dict[str, str] = {
    "DictField": "object",
    "ListField": "array",
}


def _const(node: ast.AST | None) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    return None


def _const_str(node: ast.AST | None) -> str | None:
    value = _const(node)
    return value if isinstance(value, str) else None


def _call_name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _kwarg(call: ast.Call, name: str) -> ast.AST | None:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _base_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _base_name(node.value)
    return None


def _module_imports(tree: ast.AST) -> dict[str, str]:
    """类名 → 来源模块（仅 ``internal.schema`` / ``pkg.paginator`` 范围）。"""
    imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        if ".schema" not in node.module and "paginator" not in node.module:
            continue
        module = node.module.rsplit(".", 1)[-1]
        for alias in node.names:
            imports[alias.asname or alias.name] = module
    return imports


def _parse_validators(node: ast.AST | None) -> list[ast.AST]:
    if isinstance(node, (ast.List, ast.Tuple)):
        return list(node.elts)
    if node is not None:
        return [node]
    return []


def _validator_name(node: ast.AST) -> str | None:
    return _call_name(node)


def _literal_list(node: ast.AST | None) -> list[object] | None:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    values: list[object] = []
    for elt in node.elts:
        value = _const(elt)
        if value is None and not isinstance(elt, ast.Constant):
            return None
        values.append(value)
    return values


def _apply_validators(field: SchemaField, validators: list[ast.AST]) -> None:
    for validator in validators:
        name = _validator_name(validator)
        if name in {"DataRequired", "InputRequired", "FileRequired"}:
            field.required = True
        elif name == "Optional":
            if field.required is not True:
                field.required = False
        elif name in {"Length", "FileSize"} and isinstance(validator, ast.Call):
            max_node = _kwarg(validator, "max") or _kwarg(validator, "max_size")
            max_value = _const(max_node)
            if isinstance(max_value, int):
                field.max_length = max_value if name == "Length" else None
        elif name == "NumberRange" and isinstance(validator, ast.Call):
            minimum = _const(_kwarg(validator, "min"))
            maximum = _const(_kwarg(validator, "max"))
            if isinstance(minimum, (int, float)):
                field.minimum = minimum
            if isinstance(maximum, (int, float)):
                field.maximum = maximum
        elif name in {"OneOf", "NoneOf"} and isinstance(validator, ast.Call) and validator.args:
            values = _literal_list(validator.args[0])
            if values is not None:
                field.enum = values


def _nested_items(node: ast.AST | None, imports: dict[str, str], module: str) -> Json | None:
    """把 ``fields.List`` 的元素表达式转换为 items 描述。"""
    if node is None:
        return None
    name = _call_name(node)
    if name == "Nested" and isinstance(node, ast.Call) and node.args:
        ref = _const_str(node.args[0])
        if ref is None:
            ref = _base_name(node.args[0])
        if ref:
            return {
                "type": "object",
                "ref": ref,
                "ref_module": imports.get(ref, module),
            }
        return {"type": "object"}
    if name and (name in _MARSHMALLOW_TYPES or name in _WTFORM_TYPES):
        type_name, format_name = (_MARSHMALLOW_TYPES | _WTFORM_TYPES)[name]
        item: Json = {"type": type_name}
        if format_name:
            item["format"] = format_name
        return item
    return {"type": "unknown"}


def _parse_field(
    target: str,
    value: ast.AST,
    *,
    module: str,
    imports: dict[str, str],
) -> SchemaField | None:
    if not isinstance(value, ast.Call):
        return None
    func = value.func
    field = SchemaField(name=target)
    kind_name: str | None = None
    category: str | None = None

    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "fields":
        kind_name = func.attr
        category = "marshmallow"
    elif isinstance(func, ast.Name):
        kind_name = func.id
        if kind_name in _WTFORM_TYPES:
            category = "wtforms"
        elif kind_name in _CUSTOM_FIELD_TYPES:
            category = "custom"
        elif kind_name in _MARSHMALLOW_TYPES:
            category = "marshmallow"

    if kind_name is None or category is None:
        return None

    # 1.类型
    if category == "marshmallow":
        if kind_name == "List":
            field.type = "array"
            field.items = _nested_items(value.args[0] if value.args else None, imports, module)
        elif kind_name == "Nested":
            ref = _const_str(value.args[0]) if value.args else None
            if ref is None and value.args:
                ref = _base_name(value.args[0])
            field.ref = ref
            field.ref_module = imports.get(ref or "", module)
            field.type = "object"
        elif kind_name in _MARSHMALLOW_TYPES:
            field.type, field.format = _MARSHMALLOW_TYPES[kind_name]
        else:
            field.type = "unknown"
    elif category == "wtforms":
        field.type, field.format = _WTFORM_TYPES[kind_name]
        if kind_name == "SelectMultipleField":
            field.items = {"type": "string"}
    else:
        field.type = _CUSTOM_FIELD_TYPES[kind_name]
        if field.type == "array":
            field.items = {"type": "unknown"}

    if field.type == "unknown":
        field.inferred = True

    # 2.WTForms：第一个位置参数是中文 label
    if category == "wtforms" and value.args:
        label = _const_str(value.args[0])
        if label:
            field.description = label

    # 3.marshmallow：metadata.description
    metadata = _kwarg(value, "metadata")
    if isinstance(metadata, ast.Dict):
        for key, val in zip(metadata.keys, metadata.values):
            if _const_str(key) == "description":
                description = _const_str(val)
                if description:
                    field.description = description

    # 4.required / allow_none / default
    required = _const(_kwarg(value, "required"))
    if isinstance(required, bool):
        field.required = required
    allow_none = _const(_kwarg(value, "allow_none"))
    if allow_none is True:
        field.nullable = True
    for default_kw in ("dump_default", "load_default", "default"):
        default_node = _kwarg(value, default_kw)
        if isinstance(default_node, ast.Constant) and default_node.value is None:
            field.nullable = True

    # 5.WTForms 校验器 / choices
    _apply_validators(field, _parse_validators(_kwarg(value, "validators")))
    if category == "marshmallow":
        _apply_validators(field, _parse_validators(_kwarg(value, "validate")))

    choices = _kwarg(value, "choices")
    if isinstance(choices, (ast.List, ast.Tuple)):
        values: list[object] = []
        for item in choices.elts:
            if isinstance(item, (ast.Tuple, ast.List)) and item.elts:
                value_const = _const(item.elts[0])
            else:
                value_const = _const(item)
            if value_const is not None:
                values.append(value_const)
        if values:
            field.enum = values

    return field


def _class_fields(
    node: ast.ClassDef,
    *,
    module: str,
    source: str,
    imports: dict[str, str],
) -> list[SchemaField]:
    fields: list[SchemaField] = []
    for stmt in node.body:
        if not isinstance(stmt, ast.Assign):
            continue
        if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
            continue
        parsed = _parse_field(
            stmt.targets[0].id,
            stmt.value,
            module=module,
            imports=imports,
        )
        if parsed is not None:
            fields.append(parsed)
    return fields


def _is_partial(node: ast.ClassDef) -> bool:
    for stmt in node.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in stmt.decorator_list:
            if _call_name(decorator) in {"pre_dump", "post_dump"}:
                return True
    return False


def scan_schemas(api_root: Path) -> SchemaScanResult:
    """扫描 api 树内的 schema 定义。"""
    raw: dict[tuple[str, str], SchemaClass] = {}
    bases_map: dict[tuple[str, str], list[str]] = {}
    issues: list[ScanIssue] = []

    targets: list[tuple[Path, str]] = []
    schema_dir = api_root / "internal" / "schema"
    if schema_dir.is_dir():
        for path in sorted(schema_dir.glob("*.py")):
            if path.name == "__init__.py":
                continue
            targets.append((path, path.stem))
    paginator = api_root / "pkg" / "paginator" / "paginator.py"
    if paginator.is_file():
        targets.append((paginator, "paginator"))

    for path, module in targets:
        try:
            source_text = path.read_text(encoding="utf-8")
            tree = ast.parse(source_text)
        except (OSError, SyntaxError) as exc:
            issues.append(ScanIssue(code="SCHEMA_PARSE_ERROR", path=str(path), detail=str(exc)))
            continue
        imports = _module_imports(tree)
        source = path.relative_to(api_root).as_posix()
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            fields = _class_fields(node, module=module, source=source, imports=imports)
            bases = [name for name in (_base_name(base) for base in node.bases) if name]
            raw[(module, node.name)] = SchemaClass(
                name=node.name,
                module=module,
                source=source,
                fields=fields,
                bases=bases,
                partial=_is_partial(node),
            )
            bases_map[(module, node.name)] = bases

    by_name: dict[str, list[SchemaClass]] = {}
    for cls in raw.values():
        by_name.setdefault(cls.name, []).append(cls)

    # 1.解析继承链（同模块优先，其次全局唯一）
    resolved_cache: dict[tuple[str, str], list[SchemaField]] = {}
    kind_cache: dict[tuple[str, str], str] = {}

    def resolve_base(base: str, module: str) -> SchemaClass | None:
        same = raw.get((module, base))
        if same is not None:
            return same
        candidates = by_name.get(base) or []
        if len(candidates) == 1:
            return candidates[0]
        return None

    def merged_fields(key: tuple[str, str], seen: set[tuple[str, str]]) -> list[SchemaField]:
        if key in resolved_cache:
            return resolved_cache[key]
        if key in seen:
            return []
        seen.add(key)
        cls = raw[key]
        merged: dict[str, SchemaField] = {}
        for base in reversed(cls.bases):
            target = resolve_base(base, cls.module)
            if target is None:
                continue
            for field in merged_fields((target.module, target.name), seen):
                merged[field.name] = field
        for field in cls.fields:
            merged[field.name] = field
        result = list(merged.values())
        resolved_cache[key] = result
        return result

    def class_kind(key: tuple[str, str], seen: set[tuple[str, str]]) -> str:
        if key in kind_cache:
            return kind_cache[key]
        if key in seen:
            return "unknown"
        seen.add(key)
        cls = raw[key]
        kind = "unknown"
        for base in cls.bases:
            if base == "Schema":
                kind = "schema"
                break
            if base in {"Form", "PaginatorReq"}:
                kind = "form"
                break
            target = resolve_base(base, cls.module)
            if target is not None:
                inherited = class_kind((target.module, target.name), seen)
                if inherited != "unknown":
                    kind = inherited
                    break
        if kind == "unknown":
            # 自身字段来源兜底：marshmallow 的 fields.* 不会进入 WTForms 类型表
            for field in cls.fields:
                if field.type == "string" and field.format == "binary":
                    kind = "form"
                    break
            if kind == "unknown" and cls.fields:
                kind = "schema"
        kind_cache[key] = kind
        return kind

    for key, cls in raw.items():
        cls.fields = merged_fields(key, set())
        cls.kind = class_kind(key, set())
        cls.duplicate = len(by_name.get(cls.name) or []) > 1
        if cls.duplicate:
            cls.key = f"{cls.module}.{cls.name}"
            cls.ts_name = f"{cls.name}_{cls.module}"
        else:
            cls.key = cls.name
            cls.ts_name = cls.name
        cls.ts_name = re.sub(r"[^0-9A-Za-z_$]", "_", cls.ts_name)

    return SchemaScanResult(classes=raw, by_name=by_name, issues=issues)
