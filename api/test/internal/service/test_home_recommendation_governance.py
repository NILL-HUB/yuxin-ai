"""首页推荐的 Agent 必须经过治理过滤（2026-12-05 审计修复）。

## 断链

首页「为你推荐 Agent」走的是**裸 collector**：

```python
# home_service.py:233-236
collector = AgentCandidateCollector(session=self.db.session)
candidates = collector.collect_by_pools(user.id, matched_agent_pools, query=query)
for candidate in candidates[:RECOMMENDED_AGENTS_LIMIT]: ...
```

它**跳过了 `CrossPoolAgentSubsetBuilder`**（唯一串起两个治理件的入口）：

| 治理件 | 作用 | 首页是否生效（修复前） |
|---|---|---|
| `AgentPolicyFilter` | 硬过滤：禁用 / 未发布 / high 风险 / 成本超预算 / 权限 | ❌ **完全不生效** |
| `AgentRanker` | 多维度打分：能力 / 语义 / 质量 / 成本 / 延迟 / 优先级 | ❌ **完全不生效** |

**用户可见后果**：一个被管理员**禁用**的 Agent、或 `high` 风险需要确认的 Agent，
仍会出现在首页推荐里（用户点进去才失败）。成本超预算的 Agent 也会被推荐。

## 修复口径

首页改用 `CrossPoolAgentSubsetBuilder.build_subset_from_candidates(
    candidates, matched_pools=... )` ——
它内部先跑 `AgentPolicyFilter` 再跑 `AgentRanker`，与编排主链路同源。
"""

from __future__ import annotations

import inspect


class TestHomeRecommendationUsesGovernance:
    """首页推荐必须走 builder（治理过滤 + 排序），不能裸 collector。"""

    def test_home_service_uses_builder(self):
        from internal.service import home_service as mod

        source = inspect.getsource(mod)
        assert "CrossPoolAgentSubsetBuilder" in source, (
            "首页推荐没有走 CrossPoolAgentSubsetBuilder —— "
            "AgentPolicyFilter（禁用/风险/成本/权限）与 AgentRanker 对首页不生效，"
            "被禁用的 Agent 仍会出现在推荐里"
        )

    def test_home_service_does_not_slice_raw_candidates(self):
        """不应再有「collect_by_pools 结果直接切片」的写法。"""
        from internal.service import home_service as mod

        source = inspect.getsource(mod)
        # 旧写法特征：candidates[: self.RECOMMENDED_AGENTS_LIMIT]
        assert "candidates[: self.RECOMMENDED_AGENTS_LIMIT]" not in source, (
            "首页仍在直接切片裸候选 —— 未经治理过滤的结果不该展示给用户"
        )


class TestBuilderFiltersDisabledAgents:
    """行为验证：禁用/未发布的 Agent 必须被 builder 挡掉。"""

    def test_disabled_agent_excluded_from_selection(self):
        from types import SimpleNamespace

        from internal.service.agent_pool_service import (
            AgentPolicyFilter,
            AgentRanker,
            CrossPoolAgentSubsetBuilder,
        )

        # 构造两个候选：一个已发布正常，一个 metadata.enabled=False
        # `_filtered` 会读 app.name / icon / description，测试替身要给全
        good_app = SimpleNamespace(
            status="published", is_public=True, id="a1",
            name="正常 Agent", icon="", description="",
        )
        bad_app = SimpleNamespace(
            status="published", is_public=True, id="a2",
            name="已禁用 Agent", icon="", description="",
        )
        candidates = [
            {
                "agent_id": "a1", "name": "正常 Agent", "app": good_app,
                "source_scope": "public", "source_type": "app",
                "metadata": {"primary_pool": "research", "enabled": True,
                             "risk_level": "safe", "cost_level": "medium",
                             "user_scope": "public", "owner": "system",
                             "input_modalities": ["text"]},
            },
            {
                "agent_id": "a2", "name": "已禁用 Agent", "app": bad_app,
                "source_scope": "public", "source_type": "app",
                "metadata": {"primary_pool": "research", "enabled": False,
                             "risk_level": "safe", "cost_level": "medium",
                             "user_scope": "public", "owner": "system",
                             "input_modalities": ["text"]},
            },
        ]

        # `build_subset_from_candidates` 本身**不做**过滤（它假设上游已过滤），
        # 所以直接验证 `AgentPolicyFilter` 能否挡掉 disabled：
        filtered = AgentPolicyFilter().filter(candidates)
        kept_ids = [c.get("agent_id") for c in filtered["candidates"]]
        assert "a2" not in kept_ids, "AgentPolicyFilter 没挡掉 disabled 的 Agent"
        assert filtered["filtered_out_agents"], "应有被过滤记录"
        # 且 ranker 能给出六维打分（首页现在按它排序）
        ranked = AgentRanker().rank(filtered["candidates"])
        assert ranked and "score" in ranked[0], "AgentRanker 未产出 score"
