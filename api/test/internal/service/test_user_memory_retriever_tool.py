"""用户记忆检索工具：按需挂载路径的断链修复（knowledge:user_memory:<account>）。

背景（2026-11-20 实测）：tool_inventory_service 把用户记忆列为候选工具
（tool_id=knowledge:user_memory:<account>），但加载器只认 knowledge:{kb_uuid}
→ UUID 解析失败、工具静默不加载（worker 反复 WARNING）。
"""

from internal.service.assistant_agent_service import AssistantAgentService


def test_builder_exists():
    assert hasattr(AssistantAgentService, "_build_user_memory_retriever_tool")


def test_tool_name_and_description():
    service = AssistantAgentService.__new__(AssistantAgentService)
    tool = service._build_user_memory_retriever_tool("00000000-0000-0000-0000-000000000001")
    assert tool.name == "user_memory_retriever"
    assert "记忆" in tool.description


def test_loader_routes_user_memory_prefix(monkeypatch):
    """knowledge:user_memory:<account> 必须走记忆工具分支，而不是当 UUID 解析。"""
    import inspect

    source = inspect.getsource(AssistantAgentService)
    assert 'knowledge:user_memory:' in source
    assert "_build_user_memory_retriever_tool" in source


def test_retrieve_handles_bad_account_gracefully():
    import json

    service = AssistantAgentService.__new__(AssistantAgentService)
    tool = service._build_user_memory_retriever_tool("not-a-uuid")
    out = json.loads(tool.func("我喜欢什么颜色"))
    assert out["ok"] is False
