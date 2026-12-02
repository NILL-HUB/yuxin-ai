"""内置工具**构造与参数可达性**守卫（2026-12-02 方案 C 收尾）。

## 为什么需要（真实事故）

`image_generate` / `video_generate` 曾用 `Tool(...)` 构造，而 LangChain 的 `Tool`
是**单输入**工具：`invoke({...})` 会把 dict 展开成位置参数，两个及以上字段直接抛

```
ToolException: Too many arguments to single-input tool ...
```

后果是「工具已注册、模型池已配好、场景全通，但 Agent 一调用就炸」。
单测此前只测方言/解析函数，绕过了实例化这一环 —— **全绿但不可用**。

## 本文件守两条线

1. **多参数工具必须是结构化工具**：任何 2+ 参数的工厂不得返回单输入 `Tool`；
2. **内部读取的参数必须进 schema**：工具内部 `kwargs.get("per_page")` 之类若没在
   `args_schema` 声明，Agent 根本传不进来（能力被静默截断）。

第 2 条针对的是历史缺陷：`github_issue_search` 内部读 `per_page`、`newsapi_search`
内部读 `page_size`/`language`，但 schema 只声明了一个字段 —— 这些能力长期不可达。
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

PROVIDERS_DIR = (
    Path(__file__).resolve().parents[4]
    / "internal/core/tools/builtin_tools/providers"
)

#: 依赖可选第三方包、本环境装不上就无法实例化的工具（构造合理，跳过）
_OPTIONAL_DEP_TOOLS = {"serpapi_search"}


def _iter_tool_modules():
    """遍历 provider 目录下的工具模块（每个 .py 一个工具，文件名即工厂名）。"""
    for path in sorted(PROVIDERS_DIR.glob("*/*.py")):
        if path.name in {"__init__.py", "positions.yaml", "providers.yaml"}:
            continue
        module_path = (
            "internal.core.tools.builtin_tools.providers."
            + path.parent.name
            + "."
            + path.stem
        )
        yield path, module_path


def _kwargs_reads(path: Path) -> set[str]:
    """静态提取工具内部从 ``kwargs.get("x")`` 读取的参数名。

    只看字面量键（`kwargs.get("x", ...)`）；动态键无法静态判定，忽略。
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return set()

    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "get":
            continue
        target = func.value
        if not isinstance(target, ast.Name) or target.id != "kwargs":
            continue
        if node.args and isinstance(node.args[0], ast.Constant):
            key = node.args[0].value
            if isinstance(key, str) and key:
                names.add(key)
    return names


def test_multi_arg_tools_are_structured():
    """2+ 参数的工厂不得返回**单输入** ``Tool``。

    注意判定对象是 LangChain 的 ``Tool``（单输入）而非 ``BaseTool``：
    `BaseTool` 子类（如 `RememberApprovalTool`）重写 `_run`、支持任意参数，
    是完全正确的写法 —— 只有直接构造 ``Tool(func=单参数函数)`` 才会在
    多参数时抛 `Too many arguments`。
    """
    offenders: list[str] = []
    errors: list[str] = []

    for path, module_path in _iter_tool_modules():
        if path.stem in _OPTIONAL_DEP_TOOLS:
            continue
        try:
            module = importlib.import_module(module_path)
        except Exception:  # noqa: BLE001 - 依赖缺失/模块自检失败不算本断言对象
            errors.append(path.stem)
            continue
        factory = getattr(module, path.stem, None)
        if not callable(factory):
            continue
        try:
            tool = factory()
        except Exception:  # noqa: BLE001
            errors.append(path.stem)
            continue

        schema = getattr(tool, "args_schema", None)
        if schema is None:
            continue
        try:
            properties = schema.model_json_schema().get("properties") or {}
        except Exception:  # noqa: BLE001
            continue

        # 精确判定：只有 LangChain `Tool` 本身是单输入；StructuredTool / BaseTool 子类都合法
        if len(properties) >= 2 and type(tool).__name__ == "Tool":
            offenders.append(f"{path.stem}({len(properties)} args)")

    assert not offenders, (
        "以下工具是多参数却用了单输入 Tool（运行时会抛 Too many arguments）：\n  "
        + "\n  ".join(offenders)
    )


def test_kwargs_reads_are_declared_in_schema():
    """工具内部从 kwargs 读取的参数，必须同时出现在 args_schema 里。

    否则 Agent 看不到该参数、永远只能用内部默认值 —— 「能力被静默截断」。
    """
    offenders: list[str] = []

    for path, module_path in _iter_tool_modules():
        if path.stem in _OPTIONAL_DEP_TOOLS:
            continue
        reads = _kwargs_reads(path)
        if not reads:
            continue
        try:
            module = importlib.import_module(module_path)
            factory = getattr(module, path.stem)
            tool = factory()
        except Exception:  # noqa: BLE001
            continue
        schema = getattr(tool, "args_schema", None)
        if schema is None:
            continue
        try:
            declared = set((schema.model_json_schema().get("properties") or {}).keys())
        except Exception:  # noqa: BLE001
            continue
        # 工厂期注入的上下文（build_builtin_tool / admin 配置注入），不属于调用参数：
        #   account_id 等 —— 由 build_builtin_tool 按签名注入
        #   enabled —— fetch_media 的开关来自 admin 公共 AI 配置（media_fetch）
        factory_injected = {
            "account_id", "requester", "message_id", "conversation_id",
            "session_id", "device_id", "conversation_turn", "task_id",
            "enabled",
        }
        missing = reads - declared - factory_injected
        if missing:
            offenders.append(f"{path.stem}: 内部读取但 schema 未声明 {sorted(missing)}")

    assert not offenders, (
        "以下工具的内部参数 Agent 传不进来（能力被静默截断）：\n  "
        + "\n  ".join(offenders)
    )


@pytest.mark.parametrize(
    ("module_path", "factory_name", "expected"),
    [
        # 2026-12-02 补齐的三个参数化工具（此前只有 1 个参数、其余不可达）
        (
            "internal.core.tools.builtin_tools.providers.github.github_issue_search",
            "github_issue_search",
            {"query", "per_page"},
        ),
        (
            "internal.core.tools.builtin_tools.providers.github.github_repo_search",
            "github_repo_search",
            {"query", "per_page"},
        ),
        (
            "internal.core.tools.builtin_tools.providers.newsapi.newsapi_search",
            "newsapi_search",
            {"query", "page_size", "language"},
        ),
        (
            "internal.core.tools.builtin_tools.providers.newsapi.newsapi_top_headlines",
            "newsapi_top_headlines",
            {"country", "page_size"},
        ),
    ],
)
def test_specific_tools_declare_expected_params(module_path, factory_name, expected):
    """显式锁住这几个工具的参数集合（防止后续改动又把参数删掉）。"""
    module = importlib.import_module(module_path)
    tool = getattr(module, factory_name)()
    declared = set((tool.args_schema.model_json_schema().get("properties") or {}).keys())
    assert expected <= declared, f"{factory_name} 缺少参数 {sorted(expected - declared)}"
    assert type(tool).__name__ == "StructuredTool"
