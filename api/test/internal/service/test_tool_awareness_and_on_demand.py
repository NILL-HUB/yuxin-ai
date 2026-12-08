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
            # 注：`qwen/qwen_image_edit_2509` 已由迁移 d3e4f5a6b7c8 删除
            #（2026-12-02 方案 C 由 `generation/image_generate` 统一取代），不再断言。
            ("computer_control", "computer_action"),
            ("video_render_tools", "render_video"),
            ("schedule_tool", "create_scheduled_task"),
        ):
            assert _is_prebound_builtin(provider, tool) is False, (provider, tool)

    def test_schedule_list_is_prebound_for_dedup(self):
        """`list_scheduled_tasks` 必须预挂载：「先查重再创建」是必须走得通的路径。

        2026-12-07 AB 实测：它属按需（需 request_more_tools 申请）时，模型直接调用
        得到「工具未找到」，于是只能先创建 → 重复的每日提醒累积到 4 条。
        """
        assert _is_prebound_builtin("schedule_tool", "list_scheduled_tasks") is True
        # create/update 仍按需（create 原本就是；update 改动低频、改前必先 list）
        assert _is_prebound_builtin("schedule_tool", "create_scheduled_task") is False
        assert _is_prebound_builtin("schedule_tool", "update_scheduled_task") is False

    def test_os_clipboard_is_prebound(self):
        """`os_clipboard` 必须预挂载：「看我剪贴板里是什么」是直接的用户意图。

        2026-12-09 AB 实测：它在按需列表里时模型从不申请，12 次全用 os_terminal
        去探（Get-Clipboard 等）绕路，单次耗时 286 秒。schema 仅 13 行，
        预挂载成本极低——与 list_scheduled_tasks 同一类「工具可达性」问题。
        """
        assert _is_prebound_builtin("host_os", "os_clipboard") is True
        # 同族的高危/低频工具仍按需，不要连带放开
        assert _is_prebound_builtin("host_os", "os_recycle_bin") is False
        assert _is_prebound_builtin("host_os", "os_disk_cleanup") is False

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

    def test_renders_static_catalog_and_guidance(self):
        # 2026-11-03：目录静态化——只渲染与 query 无关的全量清单 + 纪律，
        # 「已挂载 / 近失」不再进 system（否则工具块每轮变化，前缀缓存无法复用）。
        section = AssistantAgentService._build_tool_awareness_section(
            self._decision(
                selected_tools=[{"name": "web_search", "description": "联网搜索"}],
                near_miss_tools=[
                    {"tool_name": "export_document", "description": "导出为 Word/Excel/PPT/PDF"},
                ],
                tool_catalog=[
                    {"name": "web_search", "description": "联网搜索", "domain": "web_tools"},
                    {"name": "export_document", "description": "导出为 Word", "domain": "文档工具"},
                    {"name": "qwen_image_edit_2509", "description": "图像编辑", "domain": "千问图像"},
                ],
            )
        )

        assert "## 工具获取" in section
        # 完整清单：每个工具一行，且带用途
        assert "export_document：导出为 Word" in section
        assert "qwen_image_edit_2509：图像编辑" in section
        assert "#### 文档工具" in section, "按来源分组"
        # 目录与 query 无关：不标注已挂载标记、不渲染近失候选
        assert "（已挂载）" not in section
        assert "与本请求最相关" not in section
        assert "request_more_tools" in section
        # 兜底链四步必须都在（申请 → 再申请 → 终端 → 无法完成）
        assert "原生工具" in section
        assert "os_terminal" in section
        assert "无法完成" in section

    def test_catalog_order_is_stable_regardless_of_query(self):
        """同一工具集合下，目录文本必须逐字节一致（缓存前缀稳定）。"""
        catalog = [
            {"name": "zeta", "description": "Z", "domain": "域B"},
            {"name": "alpha", "description": "A", "domain": "域A"},
            {"name": "middle", "description": "M", "domain": "域B"},
        ]
        forward = AssistantAgentService._build_tool_awareness_section(
            self._decision(tool_catalog=catalog)
        )
        backward = AssistantAgentService._build_tool_awareness_section(
            self._decision(tool_catalog=list(reversed(catalog)))
        )

        assert forward == backward
        assert forward.index("alpha") < forward.index("middle") < forward.index("zeta")

    def _budget(self, **overrides):
        base = {
            "tool_awareness_enabled": True,
            "tool_awareness_max_tools": 5,
            "tool_awareness_expand_factor": 3,
            "tool_awareness_hard_ceiling": 400,
            "tool_awareness_desc_chars": 60,
        }
        base.update(overrides)
        return base

    def test_catalog_auto_expands_for_small_overflow(self, monkeypatch):
        """初始目标不是硬指标：小幅超出时**自动扩展到全量**并注明无遗漏。

        用户明确要求「硬指标会影响结果精度」——把清单砍半会让模型看不见可用工具。
        """
        monkeypatch.setattr(
            AssistantAgentService, "_tool_awareness_budget",
            staticmethod(lambda: self._budget()),
        )
        section = AssistantAgentService._build_tool_awareness_section(
            self._decision(
                tool_catalog=[
                    {"name": f"tool{i}", "description": "用途", "domain": f"域{i % 3}"}
                    for i in range(10)  # 10 > 目标 5，但 ≤ 5×3
                ]
            )
        )
        assert section.count("：用途") == 10, "应自动扩展到全量"
        assert "已自动扩展到全量" in section

    def test_catalog_never_cuts_a_domain_in_half(self, monkeypatch):
        """超出安全扩展能力时按**整域**装载：被跳过的域给一行摘要，不出现半个域。"""
        monkeypatch.setattr(
            AssistantAgentService, "_tool_awareness_budget",
            staticmethod(lambda: self._budget()),
        )
        # 目标 5 × 倍数 3 = 15；三个域各 7 个 → 只能整装前两个（14），第三个整体跳过
        catalog = [
            {"name": f"d{d}-t{j}", "description": "用途", "domain": f"域{d}"}
            for d in range(3)
            for j in range(7)
        ]
        section = AssistantAgentService._build_tool_awareness_section(
            self._decision(tool_catalog=catalog)
        )
        for d in (0, 1):
            assert section.count(f"- d{d}-t") == 7, f"域{d} 必须整域出现（7 个）"
        assert section.count("- d2-t") == 0, "第三个域整体跳过，不应出现半截"
        assert "另有 7 个工具未列出" in section

    def test_richer_descriptions_when_under_target(self, monkeypatch):
        """总量低于初始目标时，把省下的行数换成更完整的用途（最多 2×/160 字）。"""
        monkeypatch.setattr(
            AssistantAgentService, "_tool_awareness_budget",
            staticmethod(lambda: self._budget(tool_awareness_desc_chars=10)),
        )
        long_desc = "这是一个用途特别长的工具说明文字超过十个字符"
        section = AssistantAgentService._build_tool_awareness_section(
            self._decision(
                tool_catalog=[{"name": "only", "description": long_desc, "domain": "域"}]
            )
        )
        # 初始 10 字 → 富余时放宽到 20 字
        assert long_desc[:20] in section
        assert long_desc[:21] not in section

    def test_disabled_awareness_renders_nothing(self, monkeypatch):
        monkeypatch.setattr(
            AssistantAgentService,
            "_tool_awareness_budget",
            staticmethod(lambda: {
                "tool_awareness_enabled": False,
                "tool_awareness_max_tools": 120,
                "tool_awareness_desc_chars": 60,
            }),
        )
        assert (
            AssistantAgentService._build_tool_awareness_section(
                self._decision(tool_catalog=[{"name": "x", "description": "y", "domain": "z"}])
            )
            == ""
        )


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
