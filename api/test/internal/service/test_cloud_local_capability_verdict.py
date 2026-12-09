"""云端会话申请本机能力时的确定性判定。

## 为什么需要（2026-12-09 实测）

用户在 Web/云端问「读取 C:\Windows 有多少个文件」，云端注入时本机工具已被
正确剔除，但模型不知道「这是本机能力、云端永远没有」，只会换说法反复申请——
实测 8 次 `request_more_tools`、约 8 轮 token，最后才说「做不了」。

正确体验应该是：**第一次就告诉用户「这个操作需要在你自己的电脑上执行」**。

## 判定方式

不写第二套关键词表。`build_tool_subset` 在云端注入时把被剔除的本机候选
回传在 `cloud_excluded_tools` 里，这里用**同一个 ToolSelectorService** 对这批
候选跑一次匹配——命中即说明用户要的是本机能力。
"""

from types import SimpleNamespace

import pytest

from internal.service.assistant_agent_service import AssistantAgentService


class _FakeSelector:
    """替身选择器：按预设返回，用于验证判定分支。"""

    def __init__(self, hits):
        self.hits = hits
        self.calls: list[dict] = []

    def select_tools_with_ranking(self, query, *, candidates=None, max_tools=3):
        self.calls.append({"query": query, "count": len(candidates or [])})
        return {"selected": [{"tool_name": n} for n in self.hits], "near_miss": []}


def _service(selector):
    svc = AssistantAgentService(
        db=SimpleNamespace(session=SimpleNamespace(query=lambda *a, **k: None)),
        faiss_service=None,
        conversation_service=None,
        redis_client=None,
    )
    svc.orchestrator_service = SimpleNamespace(tool_selector_service=selector)
    return svc


_EXCLUDED = [
    {"name": "os_terminal", "description": "本机终端"},
    {"name": "os_file_task", "description": "本机文件操作"},
    {"name": "computer_action", "description": "GUI 操作"},
]


def test_detects_local_capability_when_selector_hits_excluded_tool():
    selector = _FakeSelector(["os_terminal"])
    svc = _service(selector)

    verdict = svc._local_capability_in_cloud(
        "在用户电脑上执行 CMD 命令统计文件数",
        {"cloud_excluded_tools": _EXCLUDED},
    )

    assert verdict is not None
    names, alternatives = verdict
    assert "os_terminal" in names
    assert "客户端" in alternatives or "沙箱" in alternatives
    # 必须真的用了同一选择器（而不是自己写关键词判断）
    assert selector.calls and selector.calls[0]["count"] == len(_EXCLUDED)


def test_returns_none_when_selector_no_hit():
    """申请的不是本机能力（如「查汇率」）→ 不劫持，按普通缺口处理。"""
    selector = _FakeSelector([])
    svc = _service(selector)

    verdict = svc._local_capability_in_cloud(
        "查询美元兑人民币汇率", {"cloud_excluded_tools": _EXCLUDED}
    )
    assert verdict is None


def test_returns_none_without_excluded_tools():
    """设备会话/未注入目标时没有排除集 → 不做云端判定。"""
    svc = _service(_FakeSelector(["os_terminal"]))
    assert svc._local_capability_in_cloud("执行命令", {}) is None
    assert svc._local_capability_in_cloud("执行命令", None) is None


def test_returns_none_when_orchestrator_has_no_selector():
    svc = AssistantAgentService(
        db=SimpleNamespace(session=SimpleNamespace(query=lambda *a, **k: None)),
        faiss_service=None,
        conversation_service=None,
        redis_client=None,
    )
    svc.orchestrator_service = SimpleNamespace(tool_selector_service=None)
    assert (
        svc._local_capability_in_cloud("执行命令", {"cloud_excluded_tools": _EXCLUDED})
        is None
    )


def test_selector_exception_degrades_to_none():
    """探测失败不得影响主流程（按普通缺口继续）。"""

    class _Boom:
        def select_tools_with_ranking(self, *a, **k):
            raise RuntimeError("boom")

    svc = _service(_Boom())
    assert (
        svc._local_capability_in_cloud("执行命令", {"cloud_excluded_tools": _EXCLUDED})
        is None
    )
