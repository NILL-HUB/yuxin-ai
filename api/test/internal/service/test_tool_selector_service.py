"""ToolSelectorService 单元测试：关键词快通道 + LLM 兜底。

测试覆盖：
1. Pass 1: task_keywords 精确包含匹配（最高优先级）
2. Pass 2: tool_name 直接出现（次优先级）
3. Pass 3: description 子串匹配（最低优先级）
4. 三层优先级 + 跨 pass 去重
5. LLM 兜底（无关键词命中 / 关键词命中不足时补充）
6. LLM 不可用时的降级
7. 边界条件（短查询、空候选、max_tools 限制等）
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from internal.service.tool_selector_service import ToolSelectorService


# ---------------------------------------------------------------------------
# 辅助工厂
# ---------------------------------------------------------------------------

def _make_candidate(
    *,
    source_type: str = "builtin",
    name: str = "current_time",
    provider_id: str = "time",
    provider_name: str | None = None,
    description: str = "Get current system time",
    task_keywords: list[str] | None = None,
) -> dict:
    """构造一个候选工具 dict（字段名遵循 ToolCandidateCollector 输出格式）。

    注意: ToolSelectorService._normalize_candidates 读取 "name" 字段并写入 "tool_name"。
    """
    return {
        "source_type": source_type,
        "name": name,
        "provider_id": provider_id,
        "provider_name": provider_name or provider_id,
        "description": description,
        "task_keywords": task_keywords or [],
    }


def _build_service(*, language_model_service=None, builtin_tool_service=None):
    """直接构造 ToolSelectorService，绕过 @inject。"""
    return ToolSelectorService(
        builtin_tool_service=builtin_tool_service,
        language_model_service=language_model_service,
    )


# ---------------------------------------------------------------------------
# Pass 1: task_keywords 精确包含匹配
# ---------------------------------------------------------------------------

class TestPass1TaskKeywords:
    """测试第一层：task_keywords 关键词匹配。"""

    def test_task_keyword_hit_returns_keyword_match_type(self):
        """task_keywords 命中时 match_type 应为 "keyword"。"""
        svc = _build_service()
        candidates = [
            _make_candidate(
                name="current_time",
                task_keywords=["时间", "几点", "current_time"],
            ),
        ]
        result = svc.select_tools("现在几点了", candidates=candidates, max_tools=3)
        assert len(result) == 1
        assert result[0]["tool_name"] == "current_time"
        assert result[0]["match_type"] == "keyword"
        assert "keyword_hit" in result[0]["reason"]

    def test_multiple_task_keyword_hits(self):
        """多个工具同时命中 task_keywords。"""
        svc = _build_service()
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时间"]),
            _make_candidate(
                name="weather_forecast",
                provider_id="weather",
                description="Get weather forecast",
                task_keywords=["时间"],  # 故意用相同关键词测试多命中
            ),
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=5)
        assert len(result) == 2
        assert all(r["match_type"] == "keyword" for r in result)

    def test_short_keyword_below_min_length_skipped(self):
        """长度 < 2 的关键词应被跳过。"""
        svc = _build_service()
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时"]),  # 单字，太短
        ]
        # 查询长度 >= 4，但关键词太短，应走 LLM（LLM 不可用则返回空）
        result = svc.select_tools("现在几点了时间", candidates=candidates, max_tools=3)
        assert result == []

    def test_empty_task_keywords_list_skipped(self):
        """空 task_keywords 列表应被跳过。"""
        svc = _build_service()
        candidates = [
            _make_candidate(name="current_time", task_keywords=[]),
        ]
        result = svc.select_tools("现在几点了时间查询", candidates=candidates, max_tools=3)
        assert result == []

    def test_task_keyword_case_insensitive(self):
        """英文关键词应不区分大小写。"""
        svc = _build_service()
        candidates = [
            _make_candidate(
                name="web_search",
                provider_id="search",
                description="Search the web",
                task_keywords=["SEARCH", "搜索"],
            ),
        ]
        result = svc.select_tools("帮我search一下", candidates=candidates, max_tools=3)
        assert len(result) == 1
        assert result[0]["tool_name"] == "web_search"

    def test_early_return_when_keyword_hits_reach_max(self):
        """关键词命中达到 max_tools 时应提前返回，不调用 LLM。"""
        mock_lms = MagicMock()
        svc = _build_service(language_model_service=mock_lms)
        candidates = [
            _make_candidate(name="tool_a", task_keywords=["时间"]),
            _make_candidate(name="tool_b", task_keywords=["时间"]),
            _make_candidate(name="tool_c", task_keywords=["时间"]),
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=2)
        assert len(result) == 2
        # LLM 不应被调用
        mock_lms.get_feature_model.assert_not_called()


# ---------------------------------------------------------------------------
# Pass 2: tool_name 直接出现
# ---------------------------------------------------------------------------

class TestPass2ToolName:
    """测试第二层：tool_name 直接出现在查询中。"""

    def test_tool_name_appears_in_query(self):
        """tool_name（长度 >= 4）出现在查询中应命中。"""
        svc = _build_service()
        candidates = [
            _make_candidate(
                name="current_time",
                task_keywords=[],  # 无 task_keywords，强制走 Pass 2
            ),
        ]
        # "current_time" 出现在查询中
        result = svc.select_tools("请用 current_time 获取时间", candidates=candidates, max_tools=3)
        assert len(result) == 1
        assert result[0]["tool_name"] == "current_time"
        assert result[0]["match_type"] == "keyword"
        assert "tool_name_hit" in result[0]["reason"]

    def test_short_tool_name_below_min_length_skipped(self):
        """tool_name 长度 < 4 应被跳过。"""
        svc = _build_service()
        candidates = [
            _make_candidate(name="abc", task_keywords=[]),  # 3 字符，太短
        ]
        result = svc.select_tools("请用 abc 工具", candidates=candidates, max_tools=3)
        assert result == []

    def test_tool_name_takes_priority_over_keyword(self):
        """tool_name 精确点名必须优先于 task_keywords 泛化命中（2026-12-09 改口径）。

        ## 为什么推翻旧口径

        此前是「Pass 1（task_keywords）优先于 Pass 2（tool_name）」。实测
        `request_more_tools` 的申请描述

            "os_terminal 在用户电脑上执行 CMD/GitBash 命令，统计磁盘目录文件数量"

        里模型**明确写出了工具名**，却被 `cmd` 这个泛化关键词抢先标记成
        `keyword_hit:cmd`。上层因此无法区分「精确点名」与「泛化词命中」，
        连带把 `github-auth` / `llama-cpp` / `ascii-video`（它们的 task_keywords
        也含泛化的 `terminal`）一起挂载——模型申请 os_terminal 却拿到一堆无关技能。

        模型写出工具名是最强的意图信号，必须压过泛化关键词。

        跨 pass 去重仍然成立：同一工具只出现一次。
        """
        svc = _build_service()
        candidates = [
            _make_candidate(
                name="current_time",
                task_keywords=["时间"],
            ),
        ]
        result = svc.select_tools("current_time 时间", candidates=candidates, max_tools=3)
        # 只应命中一次（跨 pass 去重）
        assert len(result) == 1
        assert result[0]["reason"].startswith("tool_name_hit:"), (
            "精确点名应标记为 tool_name_hit，不应被泛化关键词抢先"
        )


# ---------------------------------------------------------------------------
# Pass 3: description 子串匹配
# ---------------------------------------------------------------------------

class TestPass3DescriptionSubstring:
    """测试第三层：description 子串匹配。"""

    def test_description_substring_hit(self):
        """查询前 12 字符出现在 description 中应命中。

        Pass 3 逻辑: match_window = query[:12]，检查 match_window in desc。
        所以 description 必须包含 match_window 作为子串。
        """
        svc = _build_service()
        candidates = [
            _make_candidate(
                name="translate_tool",
                provider_id="translate",
                description="翻译文本内容查询翻译多语言工具",
                task_keywords=[],
            ),
        ]
        # 查询前 12 字符 = "翻译文本内容查询翻译多语"，是 description 的子串
        result = svc.select_tools("翻译文本内容查询翻译多语言工具怎么用", candidates=candidates, max_tools=3)
        assert len(result) == 1
        assert result[0]["tool_name"] == "translate_tool"
        assert result[0]["match_type"] == "keyword"
        assert result[0]["reason"] == "description_substring_hit"

    def test_short_query_skips_pass3(self):
        """查询长度 < 6 应跳过 Pass 3（但仍可走 Pass 1/2）。"""
        svc = _build_service()
        candidates = [
            _make_candidate(
                name="test_tool",
                description="abc",
                task_keywords=[],
            ),
        ]
        # 查询 "abcde" 长度 5 < 6，Pass 3 被跳过；tool_name "test_tool" 未出现
        result = svc.select_tools("abcde", candidates=candidates, max_tools=3)
        assert result == []


# ---------------------------------------------------------------------------
# 跨 pass 去重 + 优先级
# ---------------------------------------------------------------------------

class TestCrossPassDedup:
    """测试跨 pass 去重和优先级。"""

    def test_same_tool_not_hit_twice_across_passes(self):
        """同一工具在多个 pass 中命中只应出现一次。"""
        svc = _build_service()
        candidates = [
            _make_candidate(
                name="current_time",
                task_keywords=["时间"],  # Pass 1 命中
                description="current_time 时间工具",  # Pass 2/3 也会命中
            ),
        ]
        result = svc.select_tools("current_time 时间", candidates=candidates, max_tools=3)
        assert len(result) == 1

    def test_pass1_priority_over_pass2(self):
        """当 Pass 1 和 Pass 2 都能命中不同工具时，reason 应反映各自 pass。"""
        svc = _build_service()
        candidates = [
            _make_candidate(name="tool_a", task_keywords=["时间"]),
            _make_candidate(
                name="current_time",
                task_keywords=[],  # 无 task_keywords
            ),
        ]
        result = svc.select_tools("时间 current_time", candidates=candidates, max_tools=3)
        assert len(result) == 2
        reasons = {r["reason"] for r in result}
        assert any(r.startswith("keyword_hit:") for r in reasons)
        assert any(r.startswith("tool_name_hit:") for r in reasons)


# ---------------------------------------------------------------------------
# 边界条件
# ---------------------------------------------------------------------------

class TestEdgeCases:
    """测试边界条件。"""

    def test_empty_query_returns_empty(self):
        """空查询应返回空列表。"""
        svc = _build_service()
        result = svc.select_tools("", candidates=[], max_tools=3)
        assert result == []

    def test_whitespace_only_query_returns_empty(self):
        """纯空格查询应返回空列表。"""
        svc = _build_service()
        result = svc.select_tools("   ", candidates=[], max_tools=3)
        assert result == []

    def test_short_query_below_min_length_skips_keyword_matching(self):
        """查询长度 < 4 应跳过关键词匹配（直接走 LLM 兜底）。"""
        mock_lms = MagicMock()
        mock_lms.get_feature_model.return_value = None
        mock_lms.get_cheap_chat_model.return_value = None
        svc = _build_service(language_model_service=mock_lms)
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时间"]),
        ]
        # 查询 "时间" 长度 2 < 4，关键词匹配被跳过
        result = svc.select_tools("时间", candidates=candidates, max_tools=3)
        # LLM 不可用 → 空结果
        assert result == []

    def test_empty_candidates_returns_empty(self):
        """空候选列表应返回空。"""
        svc = _build_service()
        result = svc.select_tools("现在几点了", candidates=[], max_tools=3)
        assert result == []

    def test_max_tools_limits_result_count(self):
        """max_tools 应限制返回数量。"""
        svc = _build_service()
        candidates = [
            _make_candidate(name=f"tool_{i}", task_keywords=["时间"])
            for i in range(10)
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=2)
        assert len(result) <= 2

    def test_candidates_with_empty_source_type_filtered(self):
        """source_type 为空的候选应被过滤。"""
        svc = _build_service()
        candidates = [
            {
                "source_type": "",  # 空，应被过滤
                "name": "tool_a",
                "provider_id": "prov",
                "description": "desc",
                "task_keywords": ["时间"],
            },
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=3)
        assert result == []


# ---------------------------------------------------------------------------
# LLM 兜底
# ---------------------------------------------------------------------------

class TestLLMFallback:
    """测试 LLM 兜底逻辑。"""

    def test_llm_called_when_no_keyword_hits(self):
        """无关键词命中时应调用 LLM。"""
        mock_lms = MagicMock()
        mock_llm = MagicMock()
        mock_lms.get_feature_model.return_value = mock_llm
        mock_lms.invoke_messages_with_probe.return_value = (
            '[{"source_type":"builtin","provider_id":"time","tool_name":"current_time","reason":"llm selected"}]'
        )
        svc = _build_service(language_model_service=mock_lms)
        candidates = [
            _make_candidate(name="current_time", task_keywords=[]),  # 无关键词
        ]
        result = svc.select_tools("帮我查时间", candidates=candidates, max_tools=3)
        mock_lms.get_feature_model.assert_called_once_with("tool_selection")
        mock_lms.invoke_messages_with_probe.assert_called_once()
        assert len(result) == 1
        assert result[0]["tool_name"] == "current_time"
        assert result[0]["match_type"] == "llm"

    def test_llm_supplements_when_keyword_hits_below_max(self):
        """关键词命中不足 max_tools 时 LLM 补充。"""
        mock_lms = MagicMock()
        mock_llm = MagicMock()
        mock_lms.get_feature_model.return_value = mock_llm
        mock_lms.invoke_messages_with_probe.return_value = (
            '[{"source_type":"builtin","provider_id":"weather","tool_name":"forecast","reason":"llm"}]'
        )
        svc = _build_service(language_model_service=mock_lms)
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时间"]),
            _make_candidate(
                name="forecast",
                provider_id="weather",
                description="weather forecast",
                task_keywords=[],  # 无关键词，走 LLM
            ),
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=3)
        assert len(result) == 2
        match_types = {r["match_type"] for r in result}
        assert "keyword" in match_types
        assert "llm" in match_types

    def test_llm_excludes_already_keyword_matched(self):
        """LLM 兜底应排除已关键词命中的工具。"""
        mock_lms = MagicMock()
        mock_llm = MagicMock()
        mock_lms.get_feature_model.return_value = mock_llm
        mock_lms.invoke_messages_with_probe.return_value = "[]"
        svc = _build_service(language_model_service=mock_lms)
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时间"]),
            _make_candidate(name="other_tool", task_keywords=["时间"]),
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=3)
        # 两个都命中关键词，LLM 被调用但返回空
        assert len(result) == 2
        assert all(r["match_type"] == "keyword" for r in result)

    def test_llm_unavailable_returns_keyword_only(self):
        """LLM 不可用时只返回关键词命中。"""
        mock_lms = MagicMock()
        mock_lms.get_feature_model.return_value = None
        mock_lms.get_cheap_chat_model.return_value = None
        svc = _build_service(language_model_service=mock_lms)
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时间"]),
            _make_candidate(name="other_tool", task_keywords=[]),
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=3)
        assert len(result) == 1
        assert result[0]["match_type"] == "keyword"

    def test_llm_fabricated_tool_filtered_out(self):
        """LLM 返回的不在候选列表中的工具应被过滤。"""
        mock_lms = MagicMock()
        mock_llm = MagicMock()
        mock_lms.get_feature_model.return_value = mock_llm
        mock_lms.invoke_messages_with_probe.return_value = (
            '[{"source_type":"builtin","provider_id":"fake","tool_name":"nonexistent","reason":"fake"}]'
        )
        svc = _build_service(language_model_service=mock_lms)
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时间"]),
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=3)
        # 关键词命中 current_time，LLM 返回的 fake 工具不在候选中 → 被过滤
        tool_names = {r["tool_name"] for r in result}
        assert "nonexistent" not in tool_names
        assert "current_time" in tool_names

    def test_llm_malformed_json_returns_empty(self):
        """LLM 返回格式错误的 JSON 应返回空（从 LLM 路径）。"""
        mock_lms = MagicMock()
        mock_llm = MagicMock()
        mock_lms.get_feature_model.return_value = mock_llm
        mock_lms.invoke_messages_with_probe.return_value = "not valid json at all"
        svc = _build_service(language_model_service=mock_lms)
        candidates = [
            _make_candidate(name="current_time", task_keywords=[]),
        ]
        result = svc.select_tools("帮我查时间", candidates=candidates, max_tools=3)
        assert result == []

    def test_no_language_model_service_returns_keyword_only(self):
        """language_model_service 为 None 时只返回关键词命中。"""
        svc = _build_service(language_model_service=None)
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时间"]),
            _make_candidate(name="other_tool", task_keywords=[]),
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=3)
        assert len(result) == 1
        assert result[0]["match_type"] == "keyword"

    def test_llm_exception_returns_keyword_only(self):
        """LLM 调用异常时应返回关键词命中（不崩溃）。"""
        mock_lms = MagicMock()
        mock_llm = MagicMock()
        mock_lms.get_feature_model.return_value = mock_llm
        mock_lms.invoke_messages_with_probe.side_effect = RuntimeError("LLM timeout")
        svc = _build_service(language_model_service=mock_lms)
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时间"]),
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=3)
        assert len(result) == 1
        assert result[0]["match_type"] == "keyword"


# ---------------------------------------------------------------------------
# candidates=None 自动收集
# ---------------------------------------------------------------------------

class TestAutoCollectBuiltin:
    """测试 candidates=None 时自动收集 builtin 工具。"""

    def test_auto_collect_uses_builtin_tool_service(self):
        """candidates=None 时应调用 builtin_tool_service.get_builtin_tools()。"""
        mock_builtin = MagicMock()
        mock_builtin.get_builtin_tools.return_value = [
            {
                "name": "time",
                "label": "Time Provider",
                "tools": [
                    {
                        "name": "current_time",
                        "description": "Get current time",
                        "task_keywords": ["时间", "几点"],
                    }
                ],
            }
        ]
        svc = _build_service(builtin_tool_service=mock_builtin)
        result = svc.select_tools("现在几点了", candidates=None, max_tools=3)
        mock_builtin.get_builtin_tools.assert_called_once()
        assert len(result) >= 1
        assert result[0]["tool_name"] == "current_time"
        assert result[0]["match_type"] == "keyword"

    def test_auto_collect_no_builtin_service_returns_empty(self):
        """builtin_tool_service 为 None 且 candidates=None 时返回空。"""
        svc = _build_service(builtin_tool_service=None)
        result = svc.select_tools("现在几点了", candidates=None, max_tools=3)
        assert result == []

    def test_auto_collect_empty_builtin_returns_empty(self):
        """builtin_tool_service 返回空列表时返回空。"""
        mock_builtin = MagicMock()
        mock_builtin.get_builtin_tools.return_value = []
        svc = _build_service(builtin_tool_service=mock_builtin)
        result = svc.select_tools("现在几点了", candidates=None, max_tools=3)
        assert result == []


# ---------------------------------------------------------------------------
# 集成场景：多 source_type
# ---------------------------------------------------------------------------

class TestMultiSourceType:
    """测试多 source_type 候选混合匹配。"""

    def test_mixed_sources_all_match_by_keyword(self):
        """builtin/api/mcp/skill/workflow 候选都应支持关键词匹配。

        注意: 关键词命中上限为 min(max_tools, _MAX_KEYWORD_HITS)，
        此处显式用 max_tools=3 只取前 3 个 source_type。
        """
        svc = _build_service()
        candidates = [
            _make_candidate(
                source_type="builtin",
                name="builtin_time",
                provider_id="time",
                task_keywords=["时间"],
            ),
            _make_candidate(
                source_type="api",
                name="api_time",
                provider_id="api_time",
                task_keywords=["时间"],
            ),
            _make_candidate(
                source_type="mcp",
                name="mcp_time",
                provider_id="mcp_time",
                task_keywords=["时间"],
            ),
        ]
        result = svc.select_tools("时间查询", candidates=candidates, max_tools=3)
        assert len(result) == 3
        source_types = {r["source_type"] for r in result}
        assert source_types == {"builtin", "api", "mcp"}

    def test_no_match_returns_empty_with_llm_unavailable(self):
        """无匹配且 LLM 不可用时返回空。"""
        svc = _build_service()
        candidates = [
            _make_candidate(name="current_time", task_keywords=["时间"]),
        ]
        # 查询不含任何关键词
        result = svc.select_tools("你好世界", candidates=candidates, max_tools=3)
        assert result == []


# ---------------------------------------------------------------------------
# 真实性回归：os_terminal 的关键词快通道命中（Agent 自主可用性链路）
# ---------------------------------------------------------------------------

class TestOsTerminalKeywordCoverage:
    """本机作业语义 query 必须经关键词快通道命中 os_terminal。

    背景：主链路工具经 assistant_agent_service 预挂载（模型直接可见）；但 multi_agent
    子任务按子任务描述自检索工具（OrchestratorService.build_tool_subset →
    ToolSelectorService），若关键词覆盖不足，子任务路径拿不到终端工具，
    「命令行是本机任务主力手段」的定位即为断链。用例直接读取 os_terminal.yaml 的
    task_keywords/description，保证测试与真实数据同源（不维护第二份副本）。
    """

    @staticmethod
    def _os_terminal_candidate() -> dict:
        import importlib
        from pathlib import Path

        import yaml

        # importlib 取子模块本体：host_os/__init__.py 导出的同名工厂函数会遮蔽包属性
        module = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.host_os.os_terminal"
        )
        tool = module.OsTerminalTool()
        data = yaml.safe_load(
            Path(module.__file__).with_suffix(".yaml").read_text(encoding="utf-8")
        ) or {}
        return _make_candidate(
            name=tool.name,
            provider_id="host_os",
            description=str(data.get("description") or tool.description),
            task_keywords=list(data.get("task_keywords") or []),
        )

    def _fast_hits(self, query: str) -> list[dict]:
        """走真实链路：_normalize_candidates（name→tool_name）→ 关键词快通道。"""
        service = _build_service()
        candidates = service._normalize_candidates([self._os_terminal_candidate()])
        return service._fast_keyword_match(query.lower(), candidates, max_tools=5)

    @pytest.mark.parametrize(
        "query",
        [
            "帮我把这个项目的依赖安装一下然后跑测试",  # 依赖安装 + 跑测试
            "用 git 提交这次改动",  # git
            "编译并构建这个项目",  # 编译 / 构建
            "看看系统里 python 进程占了多少内存",  # 进程
            "写个脚本批量处理这些文件",  # 脚本 + 批量处理
            "npm install 之后启动本地开发服务",  # npm / 本地开发
        ],
    )
    def test_work_queries_hit_os_terminal(self, query):
        hits = self._fast_hits(query)
        assert any(hit["tool_name"] == "os_terminal" for hit in hits), f"未命中: {query}"
        assert all(hit["match_type"] == "keyword" for hit in hits)

    def test_yaml_keywords_match_tool_entity_flow(self):
        """yaml 的 name 与工具类的 name 一致（positions/DB 同步依赖该一致性）。"""
        candidate = self._os_terminal_candidate()
        assert candidate["name"] == "os_terminal"
        assert candidate["task_keywords"]


class TestWeakKeywordDoesNotStarveLlmFallback:
    """宽松关键词命中不得挤占 LLM 语义兜底的名额。

    设计意图（用户明确）：关键词快通道负责「零成本命中」，未命中/不足时由 LLM 语义兜底。
    历史缺陷：description 子串（最宽松的一层）与 task_keywords/tool_name（高精度）混在同一个
    预算里——宽松命中一旦占满 max_tools 就会**完全跳过 LLM**（`len(keyword_hits) >= max_tools`
    即提前返回），语义兜底形同不存在；实测场景：max_tools=3 时两个关键词工具占位后，
    真正的文档工具只剩 1 个语义名额甚至被挤掉。
    """

    def _candidates_with_weak_hits(self):
        # 弱命中：查询前 12 字符出现在 description 里（Pass 3）
        return [
            _make_candidate(name="doc_tool", provider_id="doc", description="把内容导出成文档", task_keywords=[]),
            _make_candidate(name="weak_a", provider_id="a", description="帮我做一份交付材料并发送", task_keywords=[]),
            _make_candidate(name="weak_b", provider_id="b", description="帮我做一份交付材料并归档", task_keywords=[]),
            _make_candidate(name="weak_c", provider_id="c", description="帮我做一份交付材料并备份", task_keywords=[]),
        ]

    def test_llm_still_runs_when_only_weak_hits(self):
        """只有宽松命中时，仍必须调用 LLM（弱命中排在语义结果之后）。"""
        mock_lms = MagicMock()
        svc = _build_service(language_model_service=mock_lms)
        candidates = self._candidates_with_weak_hits()
        # 桩掉 LLM 选择：返回文档工具（模拟语义兜底的真实行为）
        svc._select_with_llm = lambda *a, **kw: [
            {
                "source_type": "builtin",
                "provider_id": "doc",
                "tool_name": "doc_tool",
                "reason": "llm_selected",
                "match_type": "llm",
            }
        ]

        result = svc.select_tools("帮我做一份交付材料并发送", candidates=candidates, max_tools=2)

        # 语义结果必须在最前面（不被宽松命中挤掉）
        assert result[0]["tool_name"] == "doc_tool"
        assert result[0]["match_type"] == "llm"
        assert len(result) == 2

    def test_strong_hits_still_short_circuit_llm(self):
        """高精度命中占满预算时保持零 LLM 调用（快通道价值不被削弱）。"""
        mock_lms = MagicMock()
        svc = _build_service(language_model_service=mock_lms)
        svc._select_with_llm = MagicMock(side_effect=AssertionError("不应调用 LLM"))
        candidates = [
            _make_candidate(name="tool_a", task_keywords=["导出"]),
            _make_candidate(name="tool_b", task_keywords=["导出"]),
        ]

        result = svc.select_tools("导出内容", candidates=candidates, max_tools=2)

        assert [item["tool_name"] for item in result] == ["tool_a", "tool_b"]
        svc._select_with_llm.assert_not_called()


class TestNearMissAndNativeFirst:
    """近失候选披露 + 原生工具优先（第五轮：工具获取架构）。

    背景：工具池每轮只挂载极少数工具，Agent 看不到"平台还有什么"时，
    缺能力不会去申请，而是用通用工具（沙箱/终端）绕远路。
    """

    def test_ranking_splits_selected_and_near_miss(self):
        svc = _build_service(language_model_service=MagicMock())
        svc._select_with_llm = lambda *a, **kw: [
            {
                "source_type": "builtin",
                "provider_id": f"p{i}",
                "tool_name": f"tool_{i}",
                "reason": "x",
                "match_type": "llm",
            }
            for i in range(8)
        ]
        candidates = [
            _make_candidate(name=f"tool_{i}", provider_id=f"p{i}", description="d")
            for i in range(8)
        ]

        result = svc.select_tools_with_ranking("随便问点什么内容", candidates=candidates, max_tools=3)

        assert [t["tool_name"] for t in result["selected"]] == ["tool_0", "tool_1", "tool_2"]
        # 近失候选 = 排名紧随其后但未挂载的（仅披露，带 near_miss 标记）
        assert [t["tool_name"] for t in result["near_miss"]][:3] == ["tool_3", "tool_4", "tool_5"]
        assert all(t["match_type"] == "near_miss" for t in result["near_miss"])

    def test_select_tools_still_returns_plain_list(self):
        """旧契约（只返回选中列表）保持兼容：select_tools 是薄包装。"""
        svc = _build_service(language_model_service=MagicMock())
        svc._select_with_llm = lambda *a, **kw: [
            {
                "source_type": "builtin",
                "provider_id": "p",
                "tool_name": "tool_a",
                "reason": "x",
                "match_type": "llm",
            }
        ]
        candidates = [_make_candidate(name="tool_a", provider_id="p")]

        result = svc.select_tools("随便问点什么内容", candidates=candidates, max_tools=3)

        assert isinstance(result, list)
        assert [t["tool_name"] for t in result] == ["tool_a"]

    def test_native_tool_ranks_before_prompt_skill(self):
        """同能力时原生工具排在**提示词型技能**之前。

        提示词型技能（executor_type=prompt）没有执行体，本质是"教模型自己写脚本"，
        模型照做就落到沙箱/本机命令——历史观感「有原生工具却一直用沙箱」。
        """
        svc = _build_service(language_model_service=MagicMock())
        svc._select_with_llm = lambda *a, **kw: [
            {
                "source_type": "skill",
                "provider_id": "skill-docx",
                "tool_name": "docx",
                "reason": "x",
                "match_type": "llm",
                "executor_type": "prompt",
            },
            {
                "source_type": "builtin",
                "provider_id": "document_tools",
                "tool_name": "export_document",
                "reason": "x",
                "match_type": "llm",
                "executor_type": "",
            },
        ]
        candidates = [
            _make_candidate(source_type="skill", name="docx", provider_id="skill-docx"),
            _make_candidate(source_type="builtin", name="export_document", provider_id="document_tools"),
        ]

        result = svc.select_tools_with_ranking("导出成 Word", candidates=candidates, max_tools=2)

        assert [t["tool_name"] for t in result["selected"]] == ["export_document", "docx"]


# ---------------------------------------------------------------------------
# 关键词命中按具体度排序（2026-10-13 实测断链）
#
# 背景：关键词通道此前「凑满 max_tools 即返回」，而候选池顺序与语义无关——外部 AI 生成
# 工具的泛化关键词「视频」先占满名额，真正的专用工具（video_subtitle 的「字幕」明明命中）
# 被挤出。实测后果：小钰拿不到剪辑工具、按需申请也被同一逻辑挡住 → 整条出片链路不可达。
# ---------------------------------------------------------------------------


def _cand(name, keywords, *, source_type="builtin", description=""):
    """构造候选：字段名与采集器一致（工具名在 `name`，归一化即读它）。"""
    return {
        "source_type": source_type,
        "provider_id": "p1",
        "name": name,
        "task_keywords": keywords,
        "description": description,
    }


def test_specific_keyword_beats_generic_one_for_limited_slots():
    from internal.service.tool_selector_service import ToolSelectorService

    selector = ToolSelectorService.__new__(ToolSelectorService)
    candidates = selector._normalize_candidates([
        # 池内顺序刻意把泛化工具排在前面（复现真实候选池顺序）
        _cand("atlascloud_text_to_video", ["视频"], source_type="mcp"),
        _cand("atlascloud_image_to_video", ["视频"], source_type="mcp"),
        _cand("atlascloud_ref_to_video", ["视频"], source_type="mcp"),
        _cand("youtube_search", ["视频"], source_type="mcp"),
        _cand("video_finish", ["剪一条", "短视频", "成片"]),
        _cand("video_subtitle", ["字幕", "配字幕"]),
    ])

    hits = selector._fast_keyword_match(
        "帮我剪一条20秒短视频并配上字幕", candidates, max_tools=5
    )
    picked = [h["tool_name"] for h in hits]

    assert "video_finish" in picked, "更具体的「剪一条/短视频」必须挤进名额"
    assert "video_subtitle" in picked, "「字幕」命中不应被泛化「视频」挤出"


def test_equal_specificity_keeps_pool_order():
    """同具体度保持池内相对顺序（稳定排序，避免抖动）。"""
    from internal.service.tool_selector_service import ToolSelectorService

    selector = ToolSelectorService.__new__(ToolSelectorService)
    candidates = selector._normalize_candidates([
        _cand("first_tool", ["字幕"]),
        _cand("second_tool", ["字幕"]),
    ])
    # 查询需 ≥ _MIN_QUERY_LEN_FOR_KEYWORD(4) 才启用关键词通道
    hits = selector._fast_keyword_match("给视频加字幕", candidates, max_tools=5)
    assert [h["tool_name"] for h in hits] == ["first_tool", "second_tool"]


def test_internal_score_field_is_not_leaked():
    """排序用的内部字段 `_kw_len` 不得泄漏给调用方。"""
    from internal.service.tool_selector_service import ToolSelectorService

    selector = ToolSelectorService.__new__(ToolSelectorService)
    candidates = selector._normalize_candidates([_cand("video_finish", ["剪一条"])])
    hits = selector._fast_keyword_match("剪一条短视频", candidates, max_tools=5)
    assert hits and "_kw_len" not in hits[0]


# ---------------------------------------------------------------------------
# 向量召回通道（2026-10-15）
# ---------------------------------------------------------------------------


class _DeterministicEmbeddings:
    """确定性替身：第 0 维 = 文本是否含目标词（模拟语义相近）。"""

    def __init__(self, target: str = "视频") -> None:
        self.target = target
        self.doc_calls = 0

    def _vec(self, text: str) -> list[float]:
        return [1.0 if self.target in (text or "") else 0.0, 1.0]

    def embed_documents(self, texts):
        self.doc_calls += 1
        return [self._vec(t) for t in texts]

    def embed_query(self, query: str) -> list[float]:
        return self._vec(query)


def _service_with_embeddings(embeddings=None):
    from types import SimpleNamespace

    from internal.service.tool_selector_service import ToolSelectorService

    service = ToolSelectorService.__new__(ToolSelectorService)
    service.language_model_service = None
    service.builtin_tool_service = None
    service.embeddings_service = (
        SimpleNamespace(cache_backed_embeddings=embeddings) if embeddings is not None else None
    )
    return service


def _vector_candidates():
    return [
        {"source_type": "builtin", "provider_id": "p", "provider_name": "视频工具", "tool_name": "video_trim", "description": "裁剪视频片段", "task_keywords": []},
        {"source_type": "builtin", "provider_id": "p", "provider_name": "工具", "tool_name": "tool_a", "description": "普通工具甲", "task_keywords": []},
        {"source_type": "builtin", "provider_id": "p", "provider_name": "工具", "tool_name": "tool_b", "description": "普通工具乙", "task_keywords": []},
        {"source_type": "builtin", "provider_id": "p", "provider_name": "视频工具", "tool_name": "video_concat", "description": "拼接视频片段", "task_keywords": []},
        {"source_type": "builtin", "provider_id": "p", "provider_name": "工具", "tool_name": "tool_c", "description": "普通工具丙", "task_keywords": []},
    ]


def test_vector_recall_narrows_candidates_by_similarity(monkeypatch):
    from internal.service import tool_selector_service as module

    monkeypatch.setattr(module, "_get_vector_recall_settings", lambda: (True, 2))
    embeddings = _DeterministicEmbeddings(target="视频")
    service = _service_with_embeddings(embeddings)

    narrowed = service._narrow_candidates_by_vector("帮我处理视频", _vector_candidates())

    assert len(narrowed) == 2
    # 语义相近（含"视频"）的两条排前面
    assert {c["tool_name"] for c in narrowed} == {"video_trim", "video_concat"}
    assert embeddings.doc_calls == 1


def test_vector_recall_skips_when_candidates_under_top_k(monkeypatch):
    from internal.service import tool_selector_service as module

    monkeypatch.setattr(module, "_get_vector_recall_settings", lambda: (True, 40))
    embeddings = _DeterministicEmbeddings()
    service = _service_with_embeddings(embeddings)
    candidates = _vector_candidates()

    assert service._narrow_candidates_by_vector("短视频", candidates) is candidates
    assert embeddings.doc_calls == 0


def test_vector_recall_skips_when_disabled(monkeypatch):
    from internal.service import tool_selector_service as module

    monkeypatch.setattr(module, "_get_vector_recall_settings", lambda: (False, 2))
    embeddings = _DeterministicEmbeddings()
    service = _service_with_embeddings(embeddings)
    candidates = _vector_candidates()

    assert service._narrow_candidates_by_vector("短视频", candidates) is candidates
    assert embeddings.doc_calls == 0


def test_vector_recall_fails_open_when_embeddings_unavailable(monkeypatch):
    from internal.service import tool_selector_service as module

    monkeypatch.setattr(module, "_get_vector_recall_settings", lambda: (True, 2))
    service = _service_with_embeddings(embeddings=None)

    class _Boom:
        def embed_documents(self, texts):
            raise RuntimeError("embedding 服务故障")

        def embed_query(self, query):
            raise RuntimeError("embedding 服务故障")

    service.embeddings_service = type("S", (), {"cache_backed_embeddings": _Boom()})()
    candidates = _vector_candidates()

    narrowed = service._narrow_candidates_by_vector("短视频", candidates)
    assert narrowed == candidates  # fail-open：原样返回全量候选


def test_vector_recall_settings_fall_back_to_defaults(monkeypatch):
    from internal.service import tool_selector_service as module
    from internal.service.global_control_config_service import GlobalControlConfigService

    monkeypatch.setattr(
        GlobalControlConfigService, "get_tool_selector", classmethod(lambda cls: None)
    )
    assert module._get_vector_recall_settings() == (True, 80)

    monkeypatch.setattr(
        GlobalControlConfigService,
        "get_tool_selector",
        classmethod(lambda cls: {"vector_recall_enabled": False, "vector_top_k": 12}),
    )
    assert module._get_vector_recall_settings() == (False, 12)

    monkeypatch.setattr(
        GlobalControlConfigService,
        "get_tool_selector",
        classmethod(lambda cls: {"vector_recall_enabled": "bad", "vector_top_k": 0}),
    )
    assert module._get_vector_recall_settings() == (True, 80)


def test_cosine_similarity_basic_properties():
    from internal.service.tool_selector_service import ToolSelectorService

    assert ToolSelectorService._cosine_similarity([1, 0], [1, 0]) == 1.0
    assert ToolSelectorService._cosine_similarity([1, 0], [0, 1]) == 0.0
    assert ToolSelectorService._cosine_similarity([], [1]) == 0.0


def test_selector_flow_narrows_before_llm(monkeypatch):
    """接线验证：走 LLM 语义选择的路径必须先经过向量缩窄。"""
    from unittest.mock import MagicMock

    from internal.service.tool_selector_service import ToolSelectorService

    llm_service = MagicMock()
    service = ToolSelectorService(language_model_service=llm_service)
    narrowed_calls: list[int] = []

    def _spy(query, candidates, **kwargs):
        # `**kwargs` 必须留着：缩窄接口新增了 required_capabilities / top_k
        # （2026-12-05 结构修复），签名写死会让这个**接线验证**测试失效——
        # 它验的是「缩窄有没有被调用」，不是「缩窄的签名是什么」。
        narrowed_calls.append(len(candidates))
        return candidates

    monkeypatch.setattr(service, "_narrow_candidates_by_vector", _spy)
    monkeypatch.setattr(service, "_invoke_with_probe", lambda *args, **kwargs: "")

    candidates = [_make_candidate(name=f"tool_{i}", description=f"普通描述 {i}") for i in range(5)]
    service.select_tools_with_ranking("随便问一个没有关键词的问题", candidates=candidates, max_tools=3)

    assert narrowed_calls == [5], "LLM 选择前应先经过向量缩窄"


def test_self_referential_query_excludes_knowledge_and_file_tools():
    """「你记得我在做…」应只走记忆，不能被知识库/文件中心抢走。"""
    service = _build_service()
    candidates = [
        _make_candidate(
            source_type="knowledge",
            provider_id="memory",
            provider_name="user_memory",
            name="user_memory_retriever",
            description="检索当前用户的历史记忆",
            task_keywords=["记得", "做什么"],
        ),
        _make_candidate(
            source_type="knowledge",
            provider_id="kb-1",
            provider_name="knowledge_base",
            name="抄经素材库",
            description="抄经视频素材",
            task_keywords=["抄经", "视频"],
        ),
        _make_candidate(
            source_type="builtin",
            provider_id="file_center",
            provider_name="file_center",
            name="file_center",
            description="文件中心",
            task_keywords=["文件"],
        ),
    ]

    selected = service.select_tools("你记得我在做抄经视频吗？", candidates=candidates, max_tools=5)
    names = {item["tool_name"] for item in selected}

    assert "user_memory_retriever" in names
    assert "抄经素材库" not in names
    assert "file_center" not in names


def test_explicit_knowledge_query_keeps_knowledge_tool():
    """明确问知识库/资料时不能误伤检索能力。"""
    service = _build_service()
    candidates = [
        _make_candidate(
            source_type="knowledge",
            provider_id="memory",
            provider_name="user_memory",
            name="user_memory_retriever",
            description="检索当前用户的历史记忆",
            task_keywords=["记得"],
        ),
        _make_candidate(
            source_type="knowledge",
            provider_id="kb-1",
            provider_name="knowledge_base",
            name="抄经素材库",
            description="抄经视频素材",
            task_keywords=["抄经", "视频"],
        ),
    ]

    selected = service.select_tools(
        "帮我搜一下知识库里抄经视频的资料", candidates=candidates, max_tools=5,
    )
    names = {item["tool_name"] for item in selected}
    assert "抄经素材库" in names


class TestVectorNarrowSkipWhenLowBenefit:
    """缩窄收益不足时必须跳过（向量缩窄要对全量候选算 embedding，很贵）。

    ## 实测数据（2026-11-30 生产）

    | 阶段 | 耗时 |
    |---|---|
    | 候选收集 | 0.16s（83 个） |
    | **向量缩窄** | **6.27s**（83 → 80，只砍 3 个！） |
    | LLM 选择 | 7.76s |

    `top_k=80` 是「候选 285 个」时代按 golden 集曲线定的；候选降到 83 后，
    缩窄只砍 3 个却要花 6.27s，是纯亏损。
    """

    @staticmethod
    def _service(monkeypatch, *, enabled=True, top_k=80):
        from internal.service.tool_selector_service import ToolSelectorService

        service = ToolSelectorService.__new__(ToolSelectorService)
        service.embeddings_service = None
        monkeypatch.setattr(
            "internal.service.tool_selector_service._get_vector_recall_settings",
            lambda: (enabled, top_k),
        )
        # 记录是否真的调了 embedding
        calls = {"embed": 0}

        class _FakeEmbeddings:
            def embed_documents(self, texts):
                calls["embed"] += 1
                return [[0.1, 0.2] for _ in texts]

            def embed_query(self, _q):
                calls["embed"] += 1
                return [0.1, 0.2]

        monkeypatch.setattr(
            service, "_get_cached_embeddings", lambda: _FakeEmbeddings()
        )
        return service, calls

    def test_skips_when_only_few_candidates_removed(self, monkeypatch):
        """83 个候选 / top_k=80 → 只砍 3 个，应跳过（不调 embedding）。"""
        service, calls = self._service(monkeypatch, top_k=80)
        candidates = [{"name": f"t{i}"} for i in range(83)]

        result = service._narrow_candidates_by_vector("任意查询", candidates)

        assert calls["embed"] == 0, "收益不足时不该算 embedding（实测要 6.27s）"
        assert len(result) == 83, "应原样返回全部候选"

    def test_narrows_when_benefit_is_significant(self, monkeypatch):
        """285 个候选 / top_k=80 → 砍 205 个，收益足够，应执行缩窄。"""
        service, calls = self._service(monkeypatch, top_k=80)
        candidates = [{"name": f"t{i}"} for i in range(285)]

        result = service._narrow_candidates_by_vector("任意查询", candidates)

        assert calls["embed"] > 0, "收益足够时应执行缩窄"
        assert len(result) == 80

    def test_disabled_returns_all(self, monkeypatch):
        service, calls = self._service(monkeypatch, enabled=False)
        candidates = [{"name": f"t{i}"} for i in range(285)]

        result = service._narrow_candidates_by_vector("q", candidates)

        assert calls["embed"] == 0
        assert len(result) == 285


# ---------------------------------------------------------------------------
# 时效性查询必须挂载检索工具（2026-12-05 断链修复）
# ---------------------------------------------------------------------------
#
# ## 问题
#
# `internal/core/agent/freshness_policy.classify_freshness()` 是「这条查询是否
# 需要实时信息」的**单一权威**（路由层 Conductor 用它强制走带工具 Agent，
# `required_capabilities=["web_search"]`）。但工具挂载层
# （`build_tool_subset` → 本选择器）**完全没消费它**，导致：
#
# - 路由层说「必须联网」，工具层却只按 task_keywords 碰运气；
# - `web_search.yaml` 的 task_keywords 里有「新闻」「搜索」但没有「热搜」「天气」；
# - LLM 语义通道在「看看今天的热搜」上直接返回 `[]`，
#   在「今天上海天气怎么样」上选了 `browser_action` / `web_extract`
#   （这两个只能打开**已知 URL**，不能搜索）。
#
# 结果：时效性查询挂载了一堆非检索工具，Agent 要么绕远路、要么用训练知识瞎答。
#
# ## 修复口径
#
# 选择器消费既有权威（不新写第二套关键词表）：`classify_freshness().requires_live_info`
# 为真时，把搜索类工具**确定性前置**到 selected 里（不论关键词/LLM 是否选中它）。


def _search_candidates() -> list[dict]:
    """模拟真实候选池里的检索相关工具（keyword 覆盖与生产一致）。"""
    return [
        _make_candidate(
            name="web_search",
            provider_id="web",
            description="统一网页搜索工具：按供应商优先级自动降级",
            task_keywords=["搜索", "查资料", "搜索网页", "web search", "时事", "新闻",
                           "事实核实", "调研"],
        ),
        _make_candidate(
            name="web_extract",
            provider_id="web",
            description="读取指定网页并返回可读正文文本",
            task_keywords=["网页", "读取网页", "提取内容", "抓取", "正文"],
        ),
        _make_candidate(
            name="browser_action",
            provider_id="browser",
            description="在受控浏览器中打开网页、读取页面与可交互元素",
            task_keywords=["打开网页", "浏览器", "网页操作", "browser"],
        ),
        _make_candidate(
            name="current_time",
            provider_id="time",
            description="获取当前系统时间",
            task_keywords=["时间", "几点"],
        ),
        _make_candidate(
            name="ledger",
            provider_id="memory",
            description="记账",
            task_keywords=["记账"],
        ),
    ]


class TestFreshnessQueryMountsRetrievalTool:
    """时效性查询必须挂载 `web_search`（不论关键词/LLM 是否选中）。

    这是**路由层与工具层的契约**：路由层已用 `classify_freshness` 判定「需要实时
    信息、必须检索」，工具层若不给搜索工具，这个判定就是空的。
    """

    @pytest.mark.parametrize(
        "query",
        [
            "看看今天的热搜",          # 关键词未命中 + LLM 返回 []（实测）
            "今天上海天气怎么样",      # LLM 选了 web_extract（只能打开已知 URL）
            "搜一下最新 AI 新闻",
            "帮我查一下最新的 iPhone 价格",
            "今天有什么大事发生",
            "what's the latest AI news today",
        ],
    )
    def test_search_tool_force_mounted(self, query):
        svc = _build_service()
        candidates = svc._normalize_candidates(_search_candidates())

        result = svc.select_tools_with_ranking(query, candidates=candidates, max_tools=5)
        names = [t.get("tool_name") for t in result["selected"]]

        assert "web_search" in names, (
            f"时效性查询「{query}」未挂载 web_search，实际={names}"
        )

    def test_search_tool_ranked_first(self):
        """不只是"在列表里"，还必须排第一（名额有限时不能被别的工具挤掉）。"""
        svc = _build_service()
        candidates = svc._normalize_candidates(_search_candidates())

        result = svc.select_tools_with_ranking(
            "看看今天的热搜", candidates=candidates, max_tools=3
        )
        assert result["selected"][0]["tool_name"] == "web_search"

    def test_non_freshness_query_not_force_mounted(self):
        """反向断言：非时效查询不能被硬塞搜索工具（否则每轮都挂 web_search）。"""
        svc = _build_service()
        candidates = svc._normalize_candidates(_search_candidates())

        result = svc.select_tools_with_ranking("帮我写个快速排序", candidates=candidates,
                                               max_tools=5)
        names = [t.get("tool_name") for t in result["selected"]]
        assert "web_search" not in names, f"非时效查询误挂 web_search：{names}"

    def test_user_opt_out_respected(self):
        """用户明确说「不用搜索」时不强制挂载（尊重 `_NO_SEARCH_RE`）。"""
        svc = _build_service()
        candidates = svc._normalize_candidates(_search_candidates())

        result = svc.select_tools_with_ranking(
            "今天天气怎么样，不用搜索，凭你的知识回答",
            candidates=candidates,
            max_tools=5,
        )
        names = [t.get("tool_name") for t in result["selected"]]
        assert "web_search" not in names, f"用户已拒绝联网，仍挂载：{names}"

    def test_no_search_tool_in_pool_does_not_crash(self):
        """候选池里没有搜索工具时（如租户未配置供应商）必须安静降级。"""
        svc = _build_service()
        candidates = svc._normalize_candidates([
            _make_candidate(name="current_time", provider_id="time",
                            description="获取当前系统时间"),
        ])

        result = svc.select_tools_with_ranking("看看今天的热搜", candidates=candidates,
                                               max_tools=3)
        assert isinstance(result["selected"], list)  # 不抛异常即可


class TestExactNamePriority:
    """精确点名优先 + 申请场景只信强命中（2026-12-09）。

    实测缺陷：`request_more_tools` 的申请描述里明确写了 `os_terminal`，却授了
    `github-auth` / `llama-cpp` / `ascii-video`——这三个技能的 task_keywords
    都含泛化的 `terminal`。链路两层问题：
      1. task_keywords（泛化词）先于 tool_name（精确点名）匹配 → 点名被淹没；
      2. 合并层把选择器的 `reason` 丢掉 → 上层无法区分点名与凑数。
    两条都已修，本组用例守住。
    """

    def test_named_tool_beats_generic_keyword_pollution(self):
        """点名工具 + 多个共享泛化词的无关工具，必须只有点名那个是 tool_name_hit。"""
        svc = _build_service()
        candidates = [
            _make_candidate(name="os_terminal", task_keywords=["终端", "cmd", "命令行"]),
            # 这三个是实测里被一起拉进来的无关技能：关键词都含 terminal
            _make_candidate(name="github-auth", task_keywords=["terminal", "git"]),
            _make_candidate(name="llama-cpp", task_keywords=["terminal", "模型"]),
            _make_candidate(name="ascii-video", task_keywords=["terminal", "视频"]),
        ]
        query = "os_terminal 在用户电脑上执行 CMD/GitBash 命令，统计磁盘目录文件数量"
        result = svc.select_tools(query, candidates=candidates, max_tools=5)

        by_name = {r["tool_name"]: r for r in result}
        assert by_name["os_terminal"]["reason"].startswith("tool_name_hit:"), (
            "模型明确点名 os_terminal，不能被泛化关键词抢先标记"
        )
        # 其它工具即使被泛化词带进来，也绝不能冒充「点名」
        for name in ("github-auth", "llama-cpp", "ascii-video"):
            if name in by_name:
                assert not by_name[name]["reason"].startswith("tool_name_hit:"), (
                    f"{name} 不曾在查询里被点名，不该标记为 tool_name_hit"
                )

    def test_merged_selection_preserves_reason_for_upper_layer(self):
        """合并层必须透传 reason/match_type（否则上层无法区分点名与凑数）。"""
        from types import SimpleNamespace

        from internal.service.orchestrator_service import OrchestratorService

        svc = _build_service()
        candidates = [
            _make_candidate(name="os_terminal", task_keywords=["终端"]),
            _make_candidate(name="github-auth", task_keywords=["terminal"]),
        ]
        query = "os_terminal 执行命令统计文件数"
        selected = svc.select_tools(query, candidates=candidates, max_tools=5)

        # 绕过 __init__（需要整套 DI），只注入合并所需的 ranker
        orchestrator = OrchestratorService.__new__(OrchestratorService)
        orchestrator.tool_subset_builder = SimpleNamespace(
            build_ranked_subset=lambda cands, *a, **k: {
                "selected_tools": list(cands or []),
                "backup_tools": [],
                "filtered_out_tools": [],
            }
        )

        merged = orchestrator._merge_llm_selection_with_ranked(
            candidates, selected, max_tools=5
        )
        reasons = {
            t.get("name"): str(t.get("reason") or "")
            for t in (merged.get("selected_tools") or [])
        }
        assert reasons.get("os_terminal", "").startswith("tool_name_hit:"), (
            "合并层把 reason 丢了——上层将无法区分精确点名与语义凑数"
        )


class TestUserOwnedSkillNotDemoted:
    """用户私有 prompt 技能不得被降权（2026-12-09 实测断链）。

    `_prioritize_native_tools` 会把「prompt 型技能」排到原生工具之后，理由是
    「有原生工具能干同样的事，别走教程」（docx 案例）。但**用户自己沉淀的资产**
    （如 style__* 内容风格技能）没有等价原生工具——它是参数与风格的唯一来源。
    实测：风格技能在关键词通道排第 1，重排后落到 near_miss → 加载器不装配 →
    模型拿不到，只能去逐张分析素材、搜画像文档（456s、video_analyze×57）。

    判据用 `owner_account_id` 非空（用户私有），不是靠 skill 名猜。
    """

    def test_user_owned_prompt_skill_keeps_position(self):
        from internal.service.tool_selector_service import ToolSelectorService

        hits = [
            {"source_type": "skill", "executor_type": "prompt", "owner_account_id": "acc-1",
             "tool_name": "内容风格 · 钰安", "_kw_len": 5},
            {"source_type": "builtin", "tool_name": "video_create_draft", "_kw_len": 3},
        ]
        ordered = ToolSelectorService._prioritize_native_tools(hits)
        assert ordered[0]["tool_name"] == "内容风格 · 钰安", (
            "用户私有 prompt 技能被降到原生工具之后——它没有等价原生工具可替代"
        )

    def test_platform_prompt_skill_still_demoted(self):
        """平台教程类 prompt 技能仍要降权（原生工具优先，避免绕远路）。"""
        from internal.service.tool_selector_service import ToolSelectorService

        hits = [
            {"source_type": "skill", "executor_type": "prompt", "owner_account_id": "",
             "tool_name": "docx", "_kw_len": 5},
            {"source_type": "builtin", "tool_name": "export_document", "_kw_len": 3},
        ]
        ordered = ToolSelectorService._prioritize_native_tools(hits)
        assert ordered[0]["tool_name"] == "export_document"

    def test_normalize_candidates_keeps_executor_and_owner(self):
        """守卫：`_normalize_candidates` 不得丢掉 executor_type / owner_account_id。

        这里是选择器内部的白名单重建点，历史上丢过 fingerprint 与这两个字段——
        每一次都导致下游判定静默失效（无报错）。
        """
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService()
        norm = svc._normalize_candidates([
            {
                "source_type": "skill",
                "name": "内容风格 · 钰安",
                "executor_type": "prompt",
                "owner_account_id": "acc-1",
                "description": "x",
                "task_keywords": ["按钰安风格"],
            }
        ])
        assert norm, "候选被整体丢弃"
        assert norm[0]["executor_type"] == "prompt"
        assert norm[0]["owner_account_id"] == "acc-1"
