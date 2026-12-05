"""工具池结构缺陷的结构性修复（2026-12-05）。

## 背景：为什么需要这组测试

用户质疑：「为什么 226 个工具会全部进指挥官派发后的 Agent 工具池列表？子池分类
没生效，进列表之前的语义筛选也没生效？」

实测确认三个结构性缺口（详见 `docs/superpowers/plans/2026-12-05-tool-pool-structural-fix.md`）：

| 缺口 | 证据 |
|---|---|
| `required_capabilities` 是死载荷 | Conductor 写 `['web_search']`，但 `build_tool_subset(account_id, query, max_tools)` **签名不接收** |
| `agent_pool` 从未传入 | `build(account_id)` 是唯一生产调用点，`tool_pool`/`agent_pool` 全为 None |
| 向量缩窄全局混排 | builtin 只拿到 top80 中的 16~23 个名额，其余被 mcp(36)/skill(28) 占满 |

本文件的测试覆盖三项修复的**行为契约**，防止将来有人把它们改回「实现了但没接线」。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


# ---------------------------------------------------------------------------
# ③ required_capabilities 契约
# ---------------------------------------------------------------------------


class TestRequiredCapabilitiesContract:
    """指挥官声明的必备能力必须能传到工具装配层。

    ## 断的是什么

    `ConductorService._live_info_plan()` 为时效查询硬编码
    `required_capabilities=["web_search"]`（`conductor_service.py:920`），
    这个值进了 `RoutingDecision.agent_subset["selected_agents"][0]`，
    但 `build_tool_subset()` 的签名只有 `(account_id, query, max_tools)`——
    **契约在这里断了**。工具层只能靠关键词/向量碰运气，或者靠旁路兜底硬取。

    ## 修复口径

    1. `build_tool_subset(..., required_capabilities=None)` 接收它；
    2. 调用点从 `agent_subset["selected_agents"][0]["required_capabilities"]` 取值；
    3. 必备能力对应的候选**免于向量缩窄**（不参与 261 个候选的余弦竞争）。
    """

    def test_build_tool_subset_accepts_required_capabilities(self):
        """签名必须接收 required_capabilities（否则契约无处落地）。"""
        import inspect

        from internal.service.orchestrator_service import OrchestratorService

        params = inspect.signature(OrchestratorService.build_tool_subset).parameters
        assert "required_capabilities" in params, (
            "build_tool_subset 必须接收 required_capabilities——"
            "否则 Conductor 的 required_capabilities=['web_search'] 是死载荷"
        )

    def test_required_capability_tool_survives_vector_narrowing(self):
        """必备能力对应的工具必须免于向量缩窄。

        实测（2026-12-05）：「今天上海天气怎么样」时 `web_search` 相似度仅
        0.4339，排第 115/261，被 top_k=80 砍掉。若指挥官已声明它是必备能力，
        就不该再让它参与这场余弦竞争。
        """
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        # 100 个与查询高度相似的干扰候选 + 1 个较弱但必备的
        candidates = [
            {
                "source_type": "skill",
                "name": f"filler_{i}",
                "provider_id": "p",
                "tool_name": f"filler_{i}",
                "description": "今天 天气 热搜 新闻 实时 查询 助手",
                "task_keywords": ["天气", "热搜", "新闻"],
            }
            for i in range(100)
        ]
        candidates.append({
            "source_type": "builtin",
            "name": "web_search",
            "provider_id": "web_tools",
            "tool_name": "web_search",
            "description": "统一网页搜索",           # 故意给很弱的描述
            "task_keywords": [],
            "metadata": {"capabilities": ["web_search"]},
        })

        narrowed = svc._narrow_candidates_by_vector(
            "今天上海天气怎么样",
            candidates,
            required_capabilities=["web_search"],
            top_k=10,          # 极端缩窄，确保不保送就一定被砍
        )
        names = [c.get("tool_name") for c in narrowed]

        assert "web_search" in names, (
            f"必备能力工具被向量缩窄砍掉了（narrowed={len(narrowed)}）；"
            "required_capabilities 必须让对应候选免于缩窄"
        )

    def test_required_capability_lookup_by_capability_field(self):
        """能力匹配要认 `metadata.capabilities`（builtin 的能力标识就在这里）。

        builtin 候选的 `metadata.capabilities = [tool.name]`（见
        `_collect_builtin_tools`），所以 `required_capabilities=["web_search"]`
        应该能匹配到 `web_search` 这个工具。
        """
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        candidates = svc._normalize_candidates([
            {
                "source_type": "builtin",
                "name": "web_search",
                "provider_id": "web_tools",
                "description": "统一网页搜索",
                "metadata": {"capabilities": ["web_search"]},
            },
            {
                "source_type": "builtin",
                "name": "current_time",
                "provider_id": "time",
                "description": "当前时间",
                "metadata": {"capabilities": ["current_time"]},
            },
        ])

        matched = svc._match_required_capabilities(candidates, ["web_search"])
        names = [c.get("tool_name") for c in matched]
        assert names == ["web_search"], f"能力匹配错误: {names}"


# ---------------------------------------------------------------------------
# ① agent_pool 接线
# ---------------------------------------------------------------------------


class TestAgentPoolPlumbing:
    """`agent_pool` 必须真正传到候选收集层（否则池过滤规则永远不触发）。

    ## 断的是什么

    `CrossPoolToolSubsetBuilder.build(account_id, *, tool_pool=None, agent_pool=None)`
    支持两个过滤参数，`build_subset` 里也有对应判断：

    ```python
    if tool_pool and metadata["tool_pool"] != tool_pool: continue
    if agent_pool and allowed_agent_pools and agent_pool not in allowed_agent_pools:
        return "agent_pool_not_allowed"
    ```

    但**唯一生产调用点** `orchestrator_service.py:563` 是 `build(account_id)`，
    **两个参数都没传**。所以池过滤是一段永不执行的代码。

    ## 修复口径

    `build_tool_subset(..., agent_pool=...)` 接收并透传；调用点从
    `agent_subset["selected_agents"][0]["agent_pool"]` 取值。

    注：当前 261 个候选的 `allowed_agent_pools` 全为 `[]`（空=不限制），
    所以本改动**当前不改变行为**——它是为将来填写池归属铺路，
    并让既有过滤规则从「死代码」变成「活代码」。
    """

    def test_build_tool_subset_accepts_agent_pool(self):
        import inspect

        from internal.service.orchestrator_service import OrchestratorService

        params = inspect.signature(OrchestratorService.build_tool_subset).parameters
        assert "agent_pool" in params, (
            "build_tool_subset 必须接收 agent_pool——否则 ToolPolicyFilter 的 "
            "agent_pool_not_allowed 规则永远不触发"
        )

    def test_agent_pool_is_passed_to_builder(self):
        """传了 agent_pool 就必须真的传给 builder（不能收下然后丢掉）。"""
        from internal.service.orchestrator_service import OrchestratorService

        service = OrchestratorService.__new__(OrchestratorService)
        service.feature_flag_service = None
        builder = MagicMock()
        builder.build.return_value = {"candidates": []}
        service.tool_subset_builder = builder
        service.tool_selector_service = None
        service.db = None
        service._attach_tool_awareness = lambda subset, candidates, near_miss: subset

        service.build_tool_subset(
            account_id="acc-1", query="看看今天的热搜", agent_pool="general"
        )

        builder.build.assert_called_once()
        kwargs = builder.build.call_args.kwargs
        assert kwargs.get("agent_pool") == "general", (
            f"agent_pool 未被透传给 builder（实际 kwargs={kwargs}）——"
            "这是「收下参数但丢掉」的典型中间层丢字段"
        )

    def test_filter_rejects_when_allowed_pools_declared(self):
        """填了 allowed_agent_pools 的工具，在池不匹配时应被过滤（端到端串起来）。"""
        from internal.service.tool_inventory_service import ToolPolicyFilter

        candidates = [
            {
                "id": "builtin:video:render_video",
                "name": "render_video",
                "metadata": {
                    "tool_pool": "builtin",
                    "allowed_agent_pools": ["creative"],
                    "risk_level": "safe",
                    "permission_scope": "public",
                    "user_scope": "public",
                    "owner": "system",
                    "enabled": True,
                    "requires_confirmation": False,
                    "cost_level": "medium",
                },
            }
        ]
        out = ToolPolicyFilter().filter(
            candidates, account_id="acc", agent_pool="general"
        )
        assert out["candidates"] == [], "allowed_agent_pools 声明后应被过滤"
        assert out["filtered_out_tools"][0]["reason"] == "agent_pool_not_allowed"

    def test_filter_passes_when_allowed_pools_empty(self):
        """`allowed_agent_pools=[]` 表示不限制（当前全部 261 个候选都是这样）。"""
        from internal.service.tool_inventory_service import ToolPolicyFilter

        candidates = [
            {
                "id": "builtin:web_tools:web_search",
                "name": "web_search",
                "metadata": {
                    "tool_pool": "builtin",
                    "allowed_agent_pools": [],
                    "risk_level": "safe",
                    "permission_scope": "public",
                    "user_scope": "public",
                    "owner": "system",
                    "enabled": True,
                    "requires_confirmation": False,
                    "cost_level": "medium",
                },
            }
        ]
        out = ToolPolicyFilter().filter(
            candidates, account_id="acc", agent_pool="general"
        )
        assert len(out["candidates"]) == 1, "空 allowed_agent_pools 不该被过滤"


# ---------------------------------------------------------------------------
# ② 向量缩窄按来源配额
# ---------------------------------------------------------------------------


class TestSourceQuotaAllocation:
    """向量缩窄必须按来源分配名额，不能让第三方工具占满全部名额。

    ## 实测证据（2026-12-05）

    | 查询 | top80 里 mcp | skill | builtin |
    |---|---|---|---|
    | 看看今天的热搜 | 36 | 28 | **16** |
    | 今天上海天气怎么样 | 28 | 29 | **23** |

    第三方工具（mcp + skill）占掉 60%+ 名额，builtin 只剩 16~23 个位子。
    `web_search` 在 builtin 内部排第 19/42——第一个查询勉强能进，
    第二个直接被砍。

    ## 修复口径

    全局 `top_k` 改为**按来源配额分配**：保证每种来源都有发言权，
    未用满的名额回流给其他来源（避免小来源浪费）。
    """

    def test_builtin_gets_quota_not_crowded_out(self):
        """builtin 工具不该被 mcp/skill 的大量相似候选挤掉。"""
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        # 100 个 mcp 高度相似 + 100 个 skill 高度相似 + 20 个 builtin（其中 1 个是目标）
        candidates = []
        for i in range(100):
            candidates.append({
                "source_type": "mcp", "name": f"mcp_{i}", "provider_id": "p",
                "tool_name": f"mcp_{i}",
                "description": "今天 天气 热搜 新闻 实时 查询 助手",
                "task_keywords": ["天气", "热搜", "新闻"],
            })
        for i in range(100):
            candidates.append({
                "source_type": "skill", "name": f"skill_{i}", "provider_id": "p",
                "tool_name": f"skill_{i}",
                "description": "今天 天气 热搜 新闻 实时 查询 助手",
                "task_keywords": ["天气", "热搜", "新闻"],
            })
        for i in range(20):
            candidates.append({
                "source_type": "builtin", "name": f"builtin_{i}", "provider_id": "p",
                "tool_name": f"builtin_{i}",
                "description": "辅助工具",      # 相似度较低
                "task_keywords": [],
            })

        narrowed = svc._narrow_candidates_by_vector(
            "看看今天的热搜", candidates, top_k=30
        )
        from collections import Counter
        dist = Counter(str(c.get("source_type")) for c in narrowed)

        # 全局取前 30 时 builtin 会是 0；配额后必须有名额
        assert dist.get("builtin", 0) >= 5, (
            f"builtin 只拿到 {dist.get('builtin', 0)} 个名额（分布={dict(dist)}），"
            "来源配额未生效——这正是 web_search 被挤出 top80 的机制"
        )

    def test_small_source_quota_redistributed(self):
        """小来源用不完的配额要回流，不能被浪费。

        例：只有 1 个 knowledge 候选，却按 30% 给了 30 个名额 → 浪费 29 个。
        """
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        candidates = [
            {"source_type": "knowledge", "name": "kb", "provider_id": "p",
             "tool_name": "kb", "description": "知识库"},
        ] + [
            {"source_type": "builtin", "name": f"b_{i}", "provider_id": "p",
             "tool_name": f"b_{i}", "description": "工具"}
            for i in range(50)
        ]

        narrowed = svc._narrow_candidates_by_vector("查询", candidates, top_k=40)
        # 若配额浪费，narrowed 会远小于 40
        assert len(narrowed) == 40, (
            f"缩窄后只有 {len(narrowed)} 个（期望 40）——小来源未使用完的配额没有回流"
        )

    def test_quota_never_exceeds_available(self):
        """某个来源的候选数少于配额时，不能凭空补出候选。"""
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        candidates = [
            {"source_type": "builtin", "name": f"b_{i}", "provider_id": "p",
             "tool_name": f"b_{i}", "description": "工具"}
            for i in range(3)
        ]

        narrowed = svc._narrow_candidates_by_vector("查询", candidates, top_k=80)
        assert len(narrowed) == 3, "候选不够时不能凑数"


# ---------------------------------------------------------------------------
# 端到端：搜索场景必须能靠正常通道召回（不依赖旁路兜底）
# ---------------------------------------------------------------------------


class TestSearchRecallWithoutFallback:
    """搜索场景的召回不能只靠 `_ensure_retrieval_tool` 旁路兜底。

    `_ensure_retrieval_tool` 是「从 261 个候选里硬取 web_search」的旁路，
    它保证了结果，但掩盖了「正常通道失效」这个事实。修复后应验证：
    **不靠兜底，web_search 也能通过向量/关键词通道进入候选**。
    """

    def test_search_survives_narrowing_with_required_capability(self):
        """最强保证：指挥官声明必备能力 + 配额，双保险下必然可见。"""
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        candidates = []
        for i in range(150):
            candidates.append({
                "source_type": "mcp" if i % 2 else "skill",
                "name": f"noise_{i}", "provider_id": "p", "tool_name": f"noise_{i}",
                "description": "今天 天气 热搜 新闻 实时 查询",
                "task_keywords": ["天气", "热搜", "新闻"],
            })
        candidates.append({
            "source_type": "builtin", "name": "web_search", "provider_id": "web_tools",
            "tool_name": "web_search",
            "description": "统一网页搜索工具",     # 弱描述，模拟真实
            "task_keywords": [],                    # 无关键词，模拟真实
            "metadata": {"capabilities": ["web_search"]},
        })

        narrowed = svc._narrow_candidates_by_vector(
            "看看今天的热搜",
            candidates,
            required_capabilities=["web_search"],
            top_k=20,
        )
        names = [c.get("tool_name") for c in narrowed]
        assert "web_search" in names, (
            f"即便声明了必备能力，web_search 仍在缩窄中丢失（narrowed={names}）"
        )


class TestMergePreservesSelectionOrder:
    """合并层必须保留选择器给的顺序（2026-12-05 修）。

    ## 断的是什么

    `_merge_llm_selection_with_ranked` 此前**按候选池顺序**收集命中项
    （遍历 `all_tools` 命中就 append），把选择器排好的顺序抹平。实测：

    ```
    选择器输出: [web_search, current_time, ledger]
    合并后:     [current_time, web_search, ledger]   ← search 掉到第 2
    ```

    而选择器的顺序是有语义的（必备能力 > 语义命中 > 兜底），
    `ToolRanker` 的默认排序是「无查询感知」的成本/延迟启发式，
    不该覆盖查询感知的决策。
    """

    def test_selection_order_wins_over_pool_order(self):
        from internal.service.orchestrator_service import OrchestratorService

        # 候选池顺序：current_time 在 web_search 前面
        candidates = [
            {"name": "current_time", "source_type": "builtin", "provider_id": "time"},
            {"name": "web_search", "source_type": "builtin", "provider_id": "web_tools"},
            {"name": "ledger", "source_type": "builtin", "provider_id": "memory"},
        ]
        selected = [
            {"source_type": "builtin", "provider_id": "web_tools", "tool_name": "web_search"},
            {"source_type": "builtin", "provider_id": "time", "tool_name": "current_time"},
        ]

        service = OrchestratorService.__new__(OrchestratorService)
        service.tool_subset_builder = MagicMock()
        service.tool_subset_builder.build_ranked_subset.return_value = {
            "selected_tools": candidates, "backup_tools": [],
        }

        merged = service._merge_llm_selection_with_ranked(
            candidates, selected, max_tools=3
        )
        names = [t["name"] for t in merged["selected_tools"]]

        assert names[0] == "web_search", (
            f"合并层没保留选择器顺序（实际={names}）——"
            "必备能力/检索前置会在这一层被抹平"
        )
        assert names == ["web_search", "current_time", "ledger"]


class TestEnglishKeywordNeedsWordBoundary:
    """英文关键词必须按**词边界**匹配，不能裸子串（2026-12-05 实测事故）。

    ## 事故

    「帮我查一下最新的 iPhone 价格」召回了 3 个无关工具：

    | 工具 | 命中关键词 | 机制 |
    |---|---|---|
    | `ip_lookup` | `IP` | `ip` ⊂ `iPhone` |
    | `imessage` | `phone` | `phone` ⊂ `iPhone` |
    | `findmy` | `iphone` | 字面命中，但能力不同（定位 vs 查价格） |

    `IP` 只有 2 个字母，作为子串几乎会命中任何含该组合的词。
    中文子串匹配是有效的（「记笔记」⊂「帮我记笔记」），
    但**英文裸子串**在中文语境里会不断误命中（`iPhone`/`ship`/`clip` 都含 `ip`）。

    ## 修复口径

    英文关键词（纯 ASCII 字母/数字）必须**前后有词边界**才命中；
    中文关键词仍用子串（中文没有词边界概念，子串就是正确做法）。
    """

    @pytest.mark.parametrize(
        ("keyword", "query", "should_hit"),
        [
            # 英文：必须词边界
            ("ip", "帮我查一下最新的 iPhone 价格", False),   # ip ⊂ iPhone
            ("ip", "查一下这个 IP 的归属地", True),          # 独立词
            ("phone", "帮我查一下最新的 iPhone 价格", False),  # phone ⊂ iPhone
            ("phone", "查一下这个 phone 的信息", True),
            ("ip", "ship the goods", False),                # ip ⊂ ship
            ("web search", "帮我 web search 一下", True),
            # 中文：仍用子串
            ("记笔记", "帮我记笔记一下", True),
            ("搜索", "帮我搜索最新的新闻", True),
            ("新闻", "看看今天的新闻", True),
        ],
    )
    def test_english_needs_word_boundary(self, keyword, query, should_hit):
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        candidates = [{
            "source_type": "builtin", "name": "target", "provider_id": "p",
            "tool_name": "target", "description": "测试工具",
            "task_keywords": [keyword],
        }]
        hits = svc._fast_keyword_match(query.lower(), candidates, max_tools=5)
        hit = len(hits) > 0
        assert hit == should_hit, (
            f"关键词 {keyword!r} 在 {query!r} 上命中={hit}（期望 {should_hit}）"
        )

    def test_iphone_price_query_recall_precision(self):
        """端到端：「查 iPhone 价格」不该命中 ip_lookup / imessage / findmy。"""
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        candidates = svc._normalize_candidates([
            {"source_type": "builtin", "name": "web_search", "provider_id": "web_tools",
             "description": "统一网页搜索", "task_keywords": ["搜索", "新闻"]},
            {"source_type": "builtin", "name": "ip_lookup", "provider_id": "ipinfo",
             "description": "IP 归属地查询", "task_keywords": ["IP", "ip地址"]},
            {"source_type": "skill", "name": "imessage", "provider_id": "s1",
             "description": "发短信", "task_keywords": ["imessage", "phone", "message"]},
            {"source_type": "skill", "name": "findmy", "provider_id": "s2",
             "description": "定位设备", "task_keywords": ["findmy", "iphone", "airtag"]},
        ])
        hits = svc._fast_keyword_match(
            "帮我查一下最新的 iPhone 价格".lower(), candidates, max_tools=6
        )
        names = [h.get("tool_name") for h in hits]

        assert "ip_lookup" not in names, f"IP 子串误命中 iPhone（hits={names}）"
        assert "imessage" not in names, f"phone 子串误命中 iPhone（hits={names}）"
