"""Agent 路由元数据端到端集成测试。

路由字段（primary_pool / risk_level / model_tier / routing_priority）统一由
App.agent_metadata 承载，候选 Agent 的 metadata 直接透传这些字段，并能被下游
AgentPolicyFilter / AgentRanker 正常处理。

测试场景：
    1. agent_metadata 路由字段透传到候选 metadata，缺失时降级默认值
    2. 候选可被 AgentPolicyFilter 正常处理
    3. 候选可被 AgentRanker 按 routing_priority 排序
    4. agent_metadata 缺失的 App 仍能被收集（降级默认值保证可用性）
"""

from datetime import datetime
from uuid import uuid4

from internal.entity.agent_entity import DEFAULT_AGENT_METADATA
from internal.model.app import App
from internal.service.agent_pool_service import (
    AgentCandidateCollector,
    AgentPolicyFilter,
    AgentRanker,
)


class _QueryStub:
    """支持 filter/order_by/all 链式调用的查询桩。"""

    def __init__(self, *, all_result=None):
        self._all_result = [] if all_result is None else all_result
        self.filters = []
        self.order_by_args = []

    def filter(self, *args, **kwargs):
        self.filters.append((args, kwargs))
        return self

    def order_by(self, *args):
        self.order_by_args.append(args)
        return self

    def all(self):
        return self._all_result


class _SessionStub:
    """按调用顺序依次返回预设查询结果的会话桩。"""

    def __init__(self, queries=None):
        self._queries = list(queries or [])

    def query(self, *_args, **_kwargs):
        if self._queries:
            return self._queries.pop(0)
        return _QueryStub()


def _app(**kwargs):
    defaults = {
        "id": uuid4(),
        "account_id": uuid4(),
        "name": "测试 Agent",
        "icon": "🤖",
        "description": "测试描述",
        "status": "published",
        "is_public": False,
        "agent_metadata": dict(DEFAULT_AGENT_METADATA),
        "published_at": datetime(2030, 1, 1, 0, 0, 0),
    }
    defaults.update(kwargs)
    return App(**defaults)


def _collector_for(public_apps, own_apps=None):
    return AgentCandidateCollector(
        session=_SessionStub([
            _QueryStub(all_result=public_apps),
            _QueryStub(all_result=own_apps or []),
            _QueryStub(all_result=[]),
        ])
    )


def test_candidate_carries_routing_metadata_from_app():
    """agent_metadata 中的路由字段应原样透传到候选 metadata。"""
    app_with_routing = _app(
        name="编程 Agent",
        is_public=True,
        agent_metadata={
            **DEFAULT_AGENT_METADATA,
            "primary_pool": "coding",
            "risk_level": "safe",
            "model_tier": "strong",
            "routing_priority": 10,
        },
    )
    app_with_defaults = _app(name="通用 Agent", is_public=True)

    result = _collector_for([app_with_routing, app_with_defaults]).collect(uuid4())

    app_candidates = [c for c in result if c["source_type"] == "app"]
    assert len(app_candidates) == 2
    first = app_candidates[0]
    assert first["name"] == "编程 Agent"
    assert first["metadata"]["primary_pool"] == "coding"
    assert first["metadata"]["risk_level"] == "safe"
    assert first["metadata"]["model_tier"] == "strong"
    assert first["metadata"]["routing_priority"] == 10
    second = app_candidates[1]
    assert second["name"] == "通用 Agent"
    assert second["metadata"]["primary_pool"] == "general"
    assert second["metadata"]["risk_level"] == "safe"
    assert second["metadata"]["model_tier"] == "standard"
    assert second["metadata"]["routing_priority"] == 50


def test_collect_raw_result_can_be_processed_by_policy_filter():
    """collect_raw() 输出可直接交给 AgentPolicyFilter；草稿态由两层共同拦截。"""
    published = _app(name="已发布", is_public=True, status="published")
    draft = _app(name="草稿", is_public=True, status="draft")
    collector = _collector_for([published, draft])

    raw_result = collector.collect_raw(uuid4())
    app_candidates = [
        candidate for candidate in raw_result if candidate.get("app") is not None
    ]
    # 收集阶段已丢弃草稿，避免未发布应用进入候选
    assert [candidate["app"].name for candidate in app_candidates] == ["已发布"]

    # 过滤层同样拒绝草稿（防御性双保险）
    filter_result = AgentPolicyFilter().filter([
        {
            "app": published,
            "source_scope": "public",
            "metadata": published.normalized_agent_metadata,
        },
        {
            "app": draft,
            "source_scope": "public",
            "metadata": draft.normalized_agent_metadata,
        },
    ])

    assert [c["name"] for c in filter_result["candidates"]] == ["已发布"]
    assert filter_result["filtered_out_agents"][0]["reason"] == "app_not_published"


def test_collect_result_can_be_ranked_by_agent_ranker():
    """routing_priority 参与 AgentRanker 排序。"""
    high_priority_app = _app(
        name="高优先级 Agent",
        is_public=True,
        agent_metadata={**DEFAULT_AGENT_METADATA, "routing_priority": 100},
    )
    low_priority_app = _app(
        name="低优先级 Agent",
        is_public=True,
        agent_metadata={**DEFAULT_AGENT_METADATA, "routing_priority": 10},
    )
    collector = _collector_for([high_priority_app, low_priority_app])

    result = collector.collect(uuid4())
    app_candidates = [c for c in result if c["source_type"] == "app"]
    ranked = AgentRanker().rank([
        {
            "agent_id": c["agent_id"],
            "name": c["name"],
            "semantic_score": 0.5,
            "metadata": {
                **DEFAULT_AGENT_METADATA,
                "routing_priority": c["metadata"]["routing_priority"],
            },
        }
        for c in app_candidates
    ])

    assert ranked[0]["name"] == "高优先级 Agent"
    assert ranked[1]["name"] == "低优先级 Agent"
    assert ranked[0]["score"] >= ranked[1]["score"]
    assert ranked[0]["score_breakdown"]["priority_score"] == 0.1
    assert ranked[1]["score_breakdown"]["priority_score"] == 0.01


def test_app_without_metadata_still_collected_with_defaults():
    """agent_metadata 缺失时仍被收集，并使用默认路由元数据。"""
    app_a = _app(name="Agent A", is_public=True, agent_metadata=None)
    app_b = _app(name="Agent B", is_public=True, agent_metadata=None)
    collector = _collector_for([app_a, app_b])

    result = collector.collect(uuid4())

    app_candidates = [c for c in result if c["source_type"] == "app"]
    assert len(app_candidates) == 2
    for candidate in app_candidates:
        assert candidate["metadata"]["primary_pool"] == "general"
        assert candidate["metadata"]["risk_level"] == "safe"
        assert candidate["metadata"]["model_tier"] == "standard"
        assert candidate["metadata"]["routing_priority"] == 50
