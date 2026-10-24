"""子代理身份解析器：同轮同 Agent 只解析一次（工具构建可能涉及知识库/工作流查询）。"""
from internal.service.assistant_agent_service import AssistantAgentService
from internal.service.subagent_identity_service import SubAgentIdentityService


def test_resolver_caches_by_agent_id(monkeypatch):
    calls = []

    def _resolve(_self, agent_id, **_kwargs):
        calls.append(agent_id)
        return None

    monkeypatch.setattr(SubAgentIdentityService, "resolve", _resolve)

    service = AssistantAgentService.__new__(AssistantAgentService)
    service.db = object()
    service.app_config_service = None
    service.retrieval_service = None
    resolver = service._build_subagent_identity_resolver(account=None)

    assert resolver("a1") is None
    assert resolver("a1") is None
    assert resolver("a2") is None

    assert calls == ["a1", "a2"]
