"""工具获取架构单测：能力域目录 / 提示词披露 / 按需挂载上下文注入。

设计（第五轮）：预挂载只留核心集，其余工具进「能力域目录」+「近失候选」披露，
由 Agent 用 request_more_tools 按需申请；按需挂载必须走**同一实例化路径**并注入
**同一套上下文**（否则产物类工具拿不到账号/消息，静默变成残废工具）。
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.service.assistant_agent_service import (
    AssistantAgentService,
    _build_tool_context,
    _filter_tool_factory_params,
    _is_prebound_builtin,
    _ON_DEMAND_BUILTIN_TOOLS,
)


class TestPreboundPartition:
    def test_core_tools_stay_prebound(self):
        for provider, tool in (
            ("file_center", "file_center"),
            ("web_tools", "web_search"),
            ("code_execution_tool", "execute_code"),
            ("host_os", "os_terminal"),
            ("host_os", "os_file_task"),
            ("todo_tool", "todo"),
        ):
            assert _is_prebound_builtin(provider, tool) is True, (provider, tool)

    def test_on_demand_tools_are_not_prebound(self):
        for provider, tool in (
            ("document_tools", "export_document"),
            ("qwen", "qwen_image_edit_2509"),
            ("computer_control", "computer_action"),
            ("video_render_tools", "render_video"),
            ("schedule_tool", "create_scheduled_task"),
        ):
            assert _is_prebound_builtin(provider, tool) is False, (provider, tool)

    def test_unknown_tool_defaults_to_prebound(self):
        """未登记的（provider, tool）默认按预挂载处理：新工具默认"可见即可用"，
        只有显式登记为按需的才不预挂载（避免新工具因漏登记而不可达）。"""
        assert _is_prebound_builtin("some_new_provider", "some_new_tool") is True
        assert ("some_new_provider", "some_new_tool") not in _ON_DEMAND_BUILTIN_TOOLS


class TestToolContext:
    def test_context_carries_account_under_both_names(self):
        """account_id 与 requester 同名同值：两套工具家族的参数名不同，必须都带。"""
        context = _build_tool_context(account_id=uuid4(), message_id="m1", conversation_id="c1")
        assert context["account_id"] == context["requester"]
        assert context["message_id"] == "m1"
        assert context["conversation_id"] == "c1"

    def test_factory_params_filtered_by_signature(self):
        """只传工厂接受的键：否则 TypeError（按需挂载会静默失败）。"""

        class _Factory:
            def __init__(self, account_id="", device_id=""):
                self.account_id = account_id
                self.device_id = device_id

        context = _build_tool_context(account_id="acc-1", message_id="m1", device_id="d1")
        params = _filter_tool_factory_params(_Factory, context)

        assert params == {"account_id": "acc-1", "device_id": "d1"}


class TestToolAwarenessSection:
    def _decision(self, **subset):
        base = {"selected_tools": [], "near_miss_tools": [], "capability_index": []}
        base.update(subset)
        return {"tool_subset": base}

    def test_empty_when_no_tool_data(self):
        assert AssistantAgentService._build_tool_awareness_section(None) == ""
        assert AssistantAgentService._build_tool_awareness_section({}) == ""
        assert AssistantAgentService._build_tool_awareness_section(self._decision()) == ""

    def test_renders_near_miss_and_domains_with_guidance(self):
        section = AssistantAgentService._build_tool_awareness_section(
            self._decision(
                near_miss_tools=[
                    {"tool_name": "export_document", "description": "导出为 Word/Excel/PPT/PDF"},
                ],
                capability_index=[
                    {"domain": "文档工具", "count": 1, "names": ["export_document"]},
                    {"domain": "千问图像", "count": 3, "names": ["qwen_image_edit_2509"]},
                ],
            )
        )

        assert "## 工具获取" in section
        assert "export_document" in section
        assert "文档工具（1 个）" in section
        assert "request_more_tools" in section
        # 纪律条款必须包含"优先原生工具"与"如实告知缺什么"
        assert "原生工具" in section
        assert "如实告知" in section

    def test_limits_domains_to_forty_lines(self):
        section = AssistantAgentService._build_tool_awareness_section(
            self._decision(
                capability_index=[
                    {"domain": f"域{i}", "count": 1, "names": [f"t{i}"]} for i in range(60)
                ]
            )
        )
        assert section.count("- 域") == 40


class TestOnDemandMountInjectsContext:
    def test_load_non_mcp_tool_passes_context_to_builtin_factory(self):
        """按需挂载 builtin 工具必须注入账号与消息上下文（产物类工具靠它落库/回填）。"""
        captured: dict = {}

        class _Factory:
            def __init__(self, account_id="", message_id="", conversation_id="", requester=""):
                captured.update(
                    account_id=account_id,
                    message_id=message_id,
                    conversation_id=conversation_id,
                    requester=requester,
                )
                self.name = "export_document"

        manager = SimpleNamespace(get_tool=lambda provider, tool: _Factory)
        # AssistantAgentService 是 dataclass（非 pydantic）：直接构造并只装配本次用到的依赖
        service = AssistantAgentService(
            db=SimpleNamespace(session=SimpleNamespace(query=lambda *_a, **_k: None)),
            faiss_service=None,
            conversation_service=None,
            redis_client=None,
        )
        service.app_config_service = SimpleNamespace(builtin_provider_manager=manager)
        descriptor = SimpleNamespace(
            source_type="builtin",
            provider_id="document_tools",
            name="export_document",
            tool_id="builtin:document_tools:export_document",
            runtime_name="export_document",
        )

        tool = service._load_non_mcp_tool(
            descriptor,
            account_id="acc-9",
            tool_context=_build_tool_context(
                account_id="acc-9", message_id="m-9", conversation_id="c-9"
            ),
        )

        assert tool is not None
        assert captured["account_id"] == "acc-9"
        assert captured["requester"] == "acc-9"
        assert captured["message_id"] == "m-9"
        assert captured["conversation_id"] == "c-9"
