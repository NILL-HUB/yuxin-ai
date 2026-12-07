"""搜索垂类 Agent（2026-12-05）。

## 为什么需要

用户要求：「把问题根治之后还要做一个搜索专用的垂类 Agent」。

调研发现一个断链：`agent_pool_service._BUILTIN_AGENTS` 里有
`builtin:strong_reasoning` 且 `primary_pool="research"`，
`agent_pool_entity.BUILTIN_AGENT_SUB_POOLS` 也定义了 `research` 池
（`task_keywords: ["调研","搜索","竞品","行业","报告"]`），
`conductor_service._live_info_plan` 还写着
`pool = "research" if "research" in pools else "general"`。

**但 DB 的 `sub_pool_definition` 里没有 `research` 行**（2026-07-24 被重写为
`tenant/general/code/translation/knowledge`）。后果：

1. `_match_candidate` 找不到该池 → `fallback_unknown_pool` → 降级到 general
2. `_live_info_plan` 的 `"research" in pools` 永远为 False → 永远回落 general
3. 搜索请求一直由通才 Agent 承接，没有垂类分工

本文件的测试锁定「池存在 → 路由生效 → 工具挂载正确」这条链路。
"""

from __future__ import annotations

import pytest


class TestResearchPoolExists:
    """`research` 池必须存在于 DB（而非只在内置常量里）。

    `AgentSubPoolRegistry._load_pools_from_db()` 一旦查到行就**完全替代**内置常量
    （`pools = db_pools if db_pools is not None else BUILTIN_AGENT_SUB_POOLS`），
    所以只要 DB 有行但缺 research，内置常量里的 research 就彻底失效。
    """

    def test_research_pool_in_registry(self):
        from internal.entity.agent_pool_entity import AgentSubPoolRegistry

        pools = AgentSubPoolRegistry().list_pools()
        names = {p["name"] for p in pools}

        assert "research" in names, (
            f"research 池缺失（现有={sorted(names)}）——"
            "内置常量里有但 DB 没有，导致 _match_candidate 降级到 general"
        )

    def test_research_pool_has_search_keywords(self):
        """搜索池必须带搜索类关键词，否则 task_keywords 匹配用不上。"""
        from internal.entity.agent_pool_entity import AgentSubPoolRegistry

        pool = AgentSubPoolRegistry().get_pool("research")
        assert pool["name"] == "research", f"get_pool 回落到了 {pool['name']}"

        keywords = set(pool.get("task_keywords") or [])
        for expected in ("搜索", "调研", "竞品", "行业"):
            assert expected in keywords, f"缺关键词 {expected!r}（现有={sorted(keywords)}）"

    def test_resolve_valid_agent_pools_includes_research(self):
        """`resolve_valid_agent_pools()` 是 Conductor 校验的唯一权威来源。"""
        from internal.entity.conductor_entity import resolve_valid_agent_pools

        assert "research" in resolve_valid_agent_pools()

    def test_unknown_pool_still_falls_back_to_general(self):
        """反向：新增 research 不能破坏「未知池 → general」的兜底。"""
        from internal.entity.agent_pool_entity import AgentSubPoolRegistry

        assert AgentSubPoolRegistry().normalize_pool_name("no_such_pool") == "general"


class TestFreshnessPlanUsesResearchPool:
    """时效性查询必须派给 research 池（而非永久回落到 general）。

    `_live_info_plan` 里已经写了 `pool = "research" if "research" in pools else "general"`，
    但池不存在时这行等于常数 `general`。恢复池后应自动生效——本测试锁定该行为。
    """

    @pytest.mark.parametrize(
        "query,category_at_least",
        [
            ("看看今天的热搜", "news"),
            ("今天上海天气怎么样", "fresh_domain"),
            ("搜一下最新 AI 新闻", "search"),
        ],
    )
    def test_live_info_plan_routes_to_research(self, query, category_at_least):
        from internal.service.conductor_service import ConductorService

        plan = ConductorService._live_info_plan(
            query, "test", category=category_at_least
        )
        assert plan.execution_mode == "single_agent"
        assert plan.agents, "计划里必须有 Agent 任务"
        assert plan.agents[0].agent_pool == "research", (
            f"「{query}」派给了 {plan.agents[0].agent_pool} 池，期望 research"
        )

    def test_research_agent_requires_web_search(self):
        """research 池的 Agent 必须声明 web_search 为必备能力（契约）。"""
        from internal.service.conductor_service import ConductorService

        plan = ConductorService._live_info_plan("看看今天的热搜", "test", category="news")
        caps = plan.agents[0].required_capabilities
        assert "web_search" in caps, f"必备能力缺 web_search（实际={caps}）"


class TestSearchAgentToolBudget:
    """搜索类查询的工具名额要够（搜索 + 读正文 + 浏览器 三件套）。

    `_live_info_plan` 此前把 `news` 类判成 `complexity="simple"`，
    对应 `max_tool_count=3`。搜索常需「搜索 + web_extract + browser_action」，
    3 个名额没有余量容纳其他必要工具（如 current_time 判断时效）。
    """

    def test_news_query_is_not_simple_complexity(self):
        from internal.service.conductor_service import ConductorService

        plan = ConductorService._live_info_plan("看看今天的热搜", "test", category="news")
        assert plan.complexity != "simple", (
            f"新闻类搜索仍是 simple（工具名额只有 3 个），实际={plan.complexity}"
        )

    def test_time_query_stays_simple(self):
        """反向：「现在几点」这类纯时间查询不需要多工具，保持 simple。"""
        from internal.service.conductor_service import ConductorService

        plan = ConductorService._live_info_plan("现在几点", "test", category="time")
        assert plan.complexity == "simple", (
            f"纯时间查询被提到 {plan.complexity}，会浪费工具名额与成本"
        )


class TestComplexityVocabularyAlignment:
    """`conductor` 产出的 complexity 必须被 `cost_policy` 识别（2016-12-05 修）。

    ## 断的是什么（既有缺陷，非本次引入）

    `ConductorPlan.complexity` 的取值域是 **`simple | moderate | complex`**
    （见 `conductor_entity.py:152` 与 `conductor_service.py:130` 的 Field 描述），
    但 `CostPolicyService.build_policy` 判断的是 **`"complex"` 和 `"medium"`**：

    ```python
    if task_complexity == "complex":  ... max_tool_count=10
    if task_complexity == "medium":   ... max_tool_count=6
    return {... max_tool_count=3}     # 所有非上面两个值
    ```

    **`moderate` 落进了最后的兜底分支** → 拿到 `simple` 的 3 个工具名额。
    任何判为 `moderate` 的计划（此前只有 `current_event`/`search_domain`）
    实际都按 `simple` 执行，成本策略形同虚设。
    """

    @pytest.mark.parametrize(
        ("complexity", "expected_min_tools"),
        [
            ("simple", 3),
            ("moderate", 6),   # 与 "medium" 同档
            ("complex", 10),
        ],
    )
    def test_each_complexity_tier_maps_to_expected_tool_budget(
        self, complexity, expected_min_tools
    ):
        from internal.service.cost_policy_service import CostPolicyService

        policy = CostPolicyService().build_policy(
            task_complexity=complexity,
            budget_level="normal",
            balance_credits=100.0,
        )
        assert policy["max_tool_count"] >= expected_min_tools, (
            f"complexity={complexity!r} 只拿到 {policy['max_tool_count']} 个工具名额"
            f"（期望 ≥{expected_min_tools}）——"
            "conductor 用 moderate、cost_policy 只认 medium 的名称不匹配"
        )

    def test_moderate_and_medium_are_equivalent(self):
        """`moderate` 与 `medium` 必须同档（历史调用方两种写法都有）。"""
        from internal.service.cost_policy_service import CostPolicyService

        svc = CostPolicyService()
        moderate = svc.build_policy(
            task_complexity="moderate", budget_level="normal", balance_credits=100.0
        )
        medium = svc.build_policy(
            task_complexity="medium", budget_level="normal", balance_credits=100.0
        )
        assert moderate["max_tool_count"] == medium["max_tool_count"]
        assert moderate["model_tier"] == medium["model_tier"]

    def test_unknown_complexity_defaults_to_simple(self):
        """未知值仍兜底到 simple（不能因为加了 moderate 就放宽所有未知值）。"""
        from internal.service.cost_policy_service import CostPolicyService

        policy = CostPolicyService().build_policy(
            task_complexity="nonsense", budget_level="normal", balance_credits=100.0
        )
        assert policy["max_tool_count"] == 3


class TestSearchAgentSeed:
    """搜索垂类 Agent 的 seed 契约（幂等 + 路由元数据）。

    池只是**路由标签**，真正的执行者是 App：`AgentPoolService.collect()`
    收集已发布 App，按 `metadata.primary_pool` 匹配到池。没有 App，池就是空的。
    """

    def test_tools_are_dict_shape(self):
        """`tools` 必须是 `{type, provider_id, tool_id, params}` dict 结构。

        `create_platform_app_for_admin` 直接把它塞进 `AppConfigVersion.tools`，
        前端与运行时按 dict 的 `type/provider_id/tool_id` 实例化。
        传字符串名会静默挂不上（中间层丢字段高发点）。
        """
        from internal.service.search_agent_seed_service import SEARCH_AGENT_TOOLS

        assert SEARCH_AGENT_TOOLS, "搜索 Agent 必须预挂载检索工具"
        for tool in SEARCH_AGENT_TOOLS:
            assert isinstance(tool, dict), f"tools 项必须是 dict，实际={type(tool)}"
            for key in ("type", "provider_id", "tool_id"):
                assert key in tool, f"tools 项缺 {key}：{tool}"

    def test_search_tools_cover_retrieval_triad(self):
        """检索三件套：搜索 + 读正文 + 浏览器。"""
        from internal.service.search_agent_seed_service import SEARCH_AGENT_TOOLS

        tool_ids = {t["tool_id"] for t in SEARCH_AGENT_TOOLS}
        for expected in ("web_search", "web_extract", "browser_action"):
            assert expected in tool_ids, f"缺检索工具 {expected}（实际={sorted(tool_ids)}）"

    def test_no_irrelevant_tools_prebound(self):
        """垂类 Agent 只挂检索必需——不挂视频/OS/知识库等无关工具。

        预挂载工具会占 `max_tool_count` 名额；垂类是「专职检索」，
        挂无关工具既浪费名额也干扰判断。
        """
        from internal.service.search_agent_seed_service import SEARCH_AGENT_TOOLS

        tool_ids = {t["tool_id"] for t in SEARCH_AGENT_TOOLS}
        forbidden = {
            "execute_code", "render_video", "os_terminal", "create_knowledge_base",
            "image_generate", "tts_speak",
        }
        overlap = tool_ids & forbidden
        assert not overlap, f"搜索 Agent 不该预挂载 {sorted(overlap)}"

    def test_preset_prompt_has_retrieval_discipline(self):
        """提示词必须包含检索方法论的关键约束（不是空壳）。"""
        from internal.service.search_agent_seed_service import _build_preset_prompt

        prompt = _build_preset_prompt()
        assert len(prompt) > 100, "提示词过短（可能是 YAML 未同步/库未迁移）"
        # 四个核心约束：拆解、交叉验证、标注来源、失败不编造
        for marker in ("检索点", "来源", "日期"):
            assert marker in prompt, f"提示词缺关键约束 {marker!r}"

    def test_agent_metadata_points_to_research_pool(self):
        """`primary_pool` 必须是 research（路由第一优先级，semantic_score=1.0）。"""
        import inspect

        from internal.service import search_agent_seed_service as mod

        source = inspect.getsource(mod.ensure_search_agent)
        assert '"primary_pool": "research"' in source, (
            "ensure_search_agent 的 agent_metadata 里没有 primary_pool=research"
        )

    def test_memory_and_retrieval_disabled(self):
        """搜索任务只面向外部事实：不检索用户知识库、不用长期记忆。

        否则「查最新 AI 新闻」会混入用户自己的历史片段（记忆污染）。
        """
        import inspect

        from internal.service import search_agent_seed_service as mod

        source = inspect.getsource(mod.ensure_search_agent)
        assert '"long_term_memory"' in source and '"enabled": False' in source, (
            "未关闭长期记忆——搜索 Agent 会混入用户历史"
        )
        assert '"retrieval_strategy": "off"' in source, "未关闭知识库检索"


class TestSearchAgentRanksFirstInResearchPool:
    """搜索 Agent 在 research 池里必须排第一（routing_priority=100）。

    ## 池里还有谁

    - `对标账号拆解助手`（另一个 `primary_pool=research` 的 App）
    - `builtin:strong_reasoning`（`primary_pool=research`，`routing_priority=20`）

    如果搜索 Agent 的 `routing_priority` 不给高值，它会排在这些 Agent 之后，
    搜索请求可能被派给「对标拆解」这类完全不相关的执行者。
    """

    def test_search_agent_has_highest_routing_priority(self):
        from internal.service.search_agent_seed_service import SEARCH_AGENT_TOOLS  # noqa: F401
        from internal.service import search_agent_seed_service as mod
        import inspect

        source = inspect.getsource(mod.ensure_search_agent)
        assert '"routing_priority": 100' in source, (
            "搜索 Agent 的 routing_priority 必须显著高于 strong_reasoning(20)，"
            "否则 research 池里排不进第一"
        )

    def test_research_pool_sorted_by_routing_priority(self):
        """`_filter_serialized_candidates` 按 routing_priority 降序（既有契约）。"""
        from internal.service.agent_pool_service import CrossPoolAgentSubsetBuilder

        builder = CrossPoolAgentSubsetBuilder.__new__(CrossPoolAgentSubsetBuilder)
        candidates = [
            {"name": "low", "metadata": {"primary_pool": "research", "routing_priority": 10}},
            {"name": "search", "metadata": {"primary_pool": "research", "routing_priority": 100}},
            {"name": "mid", "metadata": {"primary_pool": "research", "routing_priority": 50}},
        ]
        out = builder._filter_serialized_candidates(candidates, primary_pool="research")
        names = [c["name"] for c in out["candidates"]]
        assert names == ["search", "mid", "low"], f"排序错误：{names}"


class TestTimeQueryStaysInGeneral:
    """纯时间查询不该派给搜索垂类（2026-12-05 实测发现）。

    ## 问题

    `_live_info_plan` 此前对所有时效类查询都派 `research` 池。实测
    「现在几点」也进了 research → 执行者是「小钰搜索」（专职检索员，
    提示词是拆解/交叉验证/来源标注），它会去检索而不是直接用
    `current_time` 回答：**既慢又浪费搜索额度**。

    ## 修复口径

    只有**真正需要检索**的类别（`news`/`search`/`fresh_domain`/
    `english_fresh`/`current_event`/`search_domain`）才派 research；
    `time` 留 general。
    """

    def test_time_category_routes_to_general(self):
        from internal.service.conductor_service import ConductorService

        plan = ConductorService._live_info_plan("现在几点", "t", category="time")
        assert plan.agents[0].agent_pool == "general", (
            f"纯时间查询被派到 {plan.agents[0].agent_pool} 池——"
            "会让专职检索员去搜「现在几点」"
        )

    @pytest.mark.parametrize(
        "category",
        ["news", "search", "fresh_domain", "english_fresh", "current_event", "search_domain"],
    )
    def test_retrieval_categories_route_to_research(self, category):
        from internal.service.conductor_service import ConductorService

        plan = ConductorService._live_info_plan("测试查询", "t", category=category)
        assert plan.agents[0].agent_pool == "research"

    def test_missing_research_pool_falls_back_to_general(self, monkeypatch):
        """research 池不存在时回落 general（fail-open，不阻断）。"""
        from internal.service import conductor_service as mod

        monkeypatch.setattr(
            mod, "resolve_valid_agent_pools", lambda: {"general", "code"}
        )
        plan = mod.ConductorService._live_info_plan("今天的热搜", "t", category="news")
        assert plan.agents[0].agent_pool == "general", "池缺失时必须回落 general"


class TestSingleFactQueriesStayInGeneral:
    """单一事实查询不该派给搜索垂类（2026-12-08 AB 归因）。

    ## 问题

    `今天杭州天气` 被判成 `fresh_domain` → 派 `research` 池 → 该池执行者的
    提示词要求「复合问题拆成 2–4 个独立检索点分别查」「关键事实至少两源」→
    模型照做，同一句天气问询发出**两个不同 query 的 web_search**，同批并行
    执行。检索计费的幂等键是 `{task}:search:{provider}:{sha1(query)}`，换词即
    新单，**两次都扣费**（实测两条 observation 都是 charged=true）。

    ## 修复口径

    判定维度要比「是否时效」更细：**时效 ≠ 需要多源研究**。
    `FreshnessDecision.single_fact` 区分出「一问一值」（天气/股价/汇率/航班/
    比分/当前时间），这类查询仍派 general（带检索工具），但不进「拆多检索点」
    的 research 垂类。
    """

    @pytest.mark.parametrize(
        "category",
        ["fresh_domain", "search_domain", "english_fresh"],
    )
    def test_single_fact_routes_to_general(self, category):
        from internal.service.conductor_service import ConductorService

        plan = ConductorService._live_info_plan(
            "今天杭州天气怎么样", "t", category=category, single_fact=True
        )
        assert plan.agents[0].agent_pool == "general", (
            f"单一事实查询被派到 {plan.agents[0].agent_pool} 池——"
            "会让专职检索员拆多个检索点、重复计费"
        )

    def test_single_fact_still_requires_web_search(self):
        """留在 general 不等于不检索：web_search 仍是必备能力。"""
        from internal.service.conductor_service import ConductorService

        plan = ConductorService._live_info_plan(
            "今天杭州天气", "t", category="fresh_domain", single_fact=True
        )
        assert "web_search" in plan.agents[0].required_capabilities

    def test_single_fact_expected_output_forbids_research(self):
        """必须显式要求「检索一次即可」，否则模型会按通用习惯换词重搜。"""
        from internal.service.conductor_service import ConductorService

        plan = ConductorService._live_info_plan(
            "今天杭州天气", "t", category="fresh_domain", single_fact=True
        )
        expected = plan.agents[0].expected_output
        assert "不要为同一对象换关键词重复检索" in expected
        # 多源研究类查询不加这条约束（它本来就该多看几家）
        research_plan = ConductorService._live_info_plan(
            "今天有什么 AI 新闻", "t", category="news", single_fact=False
        )
        assert "不要为同一对象换关键词" not in research_plan.agents[0].expected_output
