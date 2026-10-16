"""injector 注入注解守卫测试。

背景（2026-10-16 实测事故）：``ToolSelectorService.__init__`` 的
``embeddings_service: Any | None = None`` 让 injector 在构造依赖时抛
``TypeError: Injecting Any is not supported``——/assistant-agent/*、
/conversations/* 等一整片接口 500。**单测没发现**（单测直接构造服务对象、注入替身，
恰好绕过 DI），只在真实 HTTP 链路首次解析该服务时爆。

解析实现由 ``internal.core.di_annotation_guard``（单一权威）提供；本文件只做断言，
并自测守卫本身不会假阴性（伪造源码必须能检出）。
"""
from __future__ import annotations

from pathlib import Path

from internal.core.di_annotation_guard import (
    format_report,
    parse_inject_annotations,
    scan_tree,
)

# test/internal/service/x.py -> parents[3] == api 根
_API_ROOT = Path(__file__).resolve().parents[3]


def test_inject_tree_has_no_any_annotations():
    """全仓 @inject 类不得出现 Any 注入注解（真实链路会 500、单测不触发）。"""
    violations = scan_tree(_API_ROOT)
    assert violations == [], format_report(violations)


def test_guard_detects_any_in_handwritten_init():
    """自测（防假阴性）：手写 __init__ 的 `Any | None` 参数必须被检出。"""
    source = (
        "from typing import Any\n"
        "from injector import inject\n"
        "\n"
        "@inject\n"
        "class Bad:\n"
        "    def __init__(self, dep: Any | None = None):\n"
        "        self.dep = dep\n"
    )
    violations = parse_inject_annotations(source, "fake.py")
    assert len(violations) == 1
    assert violations[0].class_name == "Bad"
    assert violations[0].param == "dep"


def test_guard_detects_any_in_dataclass_field():
    """自测：@inject + @dataclass 的字段注解等价于生成的 __init__ 参数。"""
    source = (
        "from dataclasses import dataclass\n"
        "from typing import Any\n"
        "from injector import inject\n"
        "\n"
        "@inject\n"
        "@dataclass\n"
        "class Bad:\n"
        "    dep: Any\n"
    )
    violations = parse_inject_annotations(source, "fake.py")
    assert len(violations) == 1
    assert violations[0].param == "dep"


def test_guard_detects_optional_any():
    """Self-test: ``Optional[Any]`` 同样是不支持的注入点。"""
    source = (
        "from typing import Any, Optional\n"
        "from injector import inject\n"
        "\n"
        "@inject\n"
        "class Bad:\n"
        "    def __init__(self, dep: Optional[Any] = None):\n"
        "        self.dep = dep\n"
    )
    assert len(parse_inject_annotations(source, "fake.py")) == 1


def test_guard_ignores_plain_class_attr_annotation():
    """非 dataclass 的类属性注解不影响注入（pydantic PrivateAttr 实测形态）——不报。"""
    source = (
        "from typing import Any\n"
        "from injector import inject\n"
        "\n"
        "@inject\n"
        "class Ok:\n"
        "    _db: Any = None\n"
        "    def __init__(self, x: int = 0):\n"
        "        self.x = x\n"
    )
    assert parse_inject_annotations(source, "fake.py") == []


def test_guard_ignores_generic_any_parameter():
    """``dict[str, Any]`` 顶层不是 Any（本项目注入点均为具体服务类型）——不报。"""
    source = (
        "from typing import Any\n"
        "from injector import inject\n"
        "\n"
        "@inject\n"
        "class Ok:\n"
        "    def __init__(self, payload: dict[str, Any] | None = None):\n"
        "        self.payload = payload\n"
    )
    assert parse_inject_annotations(source, "fake.py") == []
