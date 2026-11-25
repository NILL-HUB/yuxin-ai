"""工具执行入口守卫：禁止业务代码绕过 ToolRuntime 直接调用工具。"""
from __future__ import annotations

import re
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[4]

# 仍允许直接 invoke 的位置（均为 LangChain Runnable/工作流嵌套执行，不是 Agent 工具选择）：
# - workflow/tool_node.py：嵌套 Workflow / Agent binding 需要传 config（环检测），不是单工具执行
# - dataset_retrieval_node.py：工作流检索节点，不是 Agent 工具池调用
_ALLOWED = {
    "internal/core/workflow/nodes/tool/tool_node.py",
    "internal/core/workflow/nodes/dataset_retrieval/dataset_retrieval_node.py",
}

_PATTERN = re.compile(r"\b(?:tool|_tool|tools\[0\])\.invoke\(")


def test_tool_invoke_only_in_runtime_or_allowlisted_workflow_nodes():
    offenders: list[str] = []
    for path in (API_ROOT / "internal").rglob("*.py"):
        parts = set(path.parts)
        if "test" in parts or "__pycache__" in parts:
            continue
        relative = path.relative_to(API_ROOT).as_posix()
        if relative in _ALLOWED or relative == "internal/core/agent/tool_runtime.py":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if _PATTERN.search(text):
            offenders.append(relative)

    assert offenders == [], (
        "以下文件绕过 ToolRuntime 直接调用工具；请改走 "
        "internal.core.agent.tool_runtime.invoke_tool：\n" + "\n".join(offenders)
    )


def test_builtin_providers_use_shared_http_client():
    """内置工具不得直连 requests/urllib；统一走 http_client/http_compat。"""
    allowed = {"worker_client.py"}  # 设备 NDJSON 流式读取需要逐行消费
    root = API_ROOT / "internal/core/tools/builtin_tools/providers"
    offenders: list[str] = []
    for path in root.rglob("*.py"):
        if path.name in allowed:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "import requests" in text or "urllib.request.urlopen" in text:
            offenders.append(path.relative_to(API_ROOT).as_posix())
    assert offenders == [], (
        "以下工具绕过统一网络出口（改用 internal.lib.http_client / http_compat）：\n"
        + "\n".join(offenders)
    )
