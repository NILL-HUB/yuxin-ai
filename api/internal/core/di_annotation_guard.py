"""injector 注入注解守卫（单一权威）。

背景（2026-10-16 实测事故）：injector 不支持把 ``typing.Any`` 作为注入点——
``@inject`` 类的注入参数若声明 ``x: Any = None`` / ``x: Any | None = None``，
``injector.get(cls)`` 在构造依赖时抛 ``TypeError: Injecting Any is not supported``。
这类缺陷**不会被单测发现**（单测习惯直接构造服务对象、注入替身，恰好绕过 DI），
只在真实 HTTP 链路首次解析该服务时爆 500——当时 ToolSelectorService 的
``embeddings_service: Any | None`` 让 /assistant-agent/*、/conversations/* 等
一整片接口同时 500。

规则（与 injector 0.21 实际行为对齐，经实测校准）：

- ``@inject`` 装饰的**类**：检查手写 ``__init__`` 的参数注解（含 kwonly）；
- 同时带 ``@dataclass`` 的类：字段注解即生成的 ``__init__`` 参数，一并检查；
- 非 dataclass 的**类属性**注解不影响注入（实测：pydantic BaseModel 子类
  ``LanguageModelManager`` 的 ``_db: Any = PrivateAttr(...)`` 可正常注入）——不检查；
- 判定口径：顶层注解剥离 ``Optional[...]`` / ``X | None`` 后恰为 ``Any`` 即违规；
  ``dict[str, Any]`` 这类泛型参数不在此列（本项目注入点均为具体服务类型）。

消费方：``test/internal/service/test_di_annotation_guard.py``。
本模块是唯一解析实现，禁止在测试内另写一套扫描（避免两套口径漂移）。
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

_SCAN_ROOTS = ("internal", "app")
_SKIP_DIR_NAMES = {"__pycache__", "test", "node_modules", ".git"}


@dataclass(frozen=True)
class AnnotationViolation:
    """一处 Any 注入违规。"""

    file: str
    line: int
    class_name: str
    param: str
    annotation: str

    def __str__(self) -> str:
        return (
            f"{self.file}:{self.line} {self.class_name}.{self.param}: "
            f"{self.annotation}（injector 不支持注入 Any）"
        )


def _is_any_annotation(node: ast.expr) -> bool:
    """顶层剥离 Optional / ``X | None`` 后是否恰为 Any。"""
    text = ast.unparse(node)
    normalized = text.replace("Optional[", "").replace("]", "")
    parts = [p.strip() for p in normalized.split("|")]
    return "Any" in parts


def _annotation_violations(
    file_label: str, class_name: str, param: str, node: ast.expr, lineno: int
) -> AnnotationViolation | None:
    if not _is_any_annotation(node):
        return None
    return AnnotationViolation(
        file=file_label,
        line=lineno,
        class_name=class_name,
        param=param,
        annotation=ast.unparse(node),
    )


def parse_inject_annotations(source: str, file_label: str) -> list[AnnotationViolation]:
    """解析单个源码文件，返回其中的 Any 注入违规。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    violations: list[AnnotationViolation] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        decorators = set()
        for d in node.decorator_list:
            if isinstance(d, ast.Name):
                decorators.add(d.id)
            elif isinstance(d, ast.Attribute):
                decorators.add(d.attr)
        if "inject" not in decorators:
            continue

        is_dataclass = "dataclass" in decorators

        for item in node.body:
            if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                for arg in [*item.args.args, *item.args.kwonlyargs]:
                    if arg.annotation is None or arg.arg == "self":
                        continue
                    v = _annotation_violations(
                        file_label, node.name, arg.arg, arg.annotation, item.lineno
                    )
                    if v:
                        violations.append(v)
            elif is_dataclass and isinstance(item, ast.AnnAssign):
                if item.annotation is None:
                    continue
                target = ast.unparse(item.target) if item.target is not None else "?"
                v = _annotation_violations(
                    file_label, node.name, target, item.annotation, item.lineno
                )
                if v:
                    violations.append(v)

    return violations


def scan_tree(root: Path) -> list[AnnotationViolation]:
    """扫描给定目录下的 ``internal/`` 与 ``app/`` 子树。"""
    violations: list[AnnotationViolation] = []
    for scan_root in _SCAN_ROOTS:
        base = root / scan_root
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel_parts = path.relative_to(root).parts
            if any(part in _SKIP_DIR_NAMES for part in rel_parts):
                continue
            label = path.relative_to(root).as_posix()
            violations.extend(
                parse_inject_annotations(
                    path.read_text(encoding="utf-8", errors="replace"), label
                )
            )
    return violations


def format_report(violations: list[AnnotationViolation]) -> str:
    if not violations:
        return "无 Any 注入违规"
    lines = ["发现 injector 不支持的 Any 注入（真实链路会 500，单测不触发）："]
    lines.extend(f"  - {v}" for v in violations)
    lines.append("修复：把参数注解改为具体服务类型（如 EmbeddingsService | None）。")
    return "\n".join(lines)
