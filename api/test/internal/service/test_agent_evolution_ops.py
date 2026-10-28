"""自进化运行保障：LLM 预算、概览、每日限额。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service import agent_evolution_service as mod
from internal.service.agent_evolution_service import AgentEvolutionService


def _service():
    service = AgentEvolutionService.__new__(AgentEvolutionService)
    service.db = MagicMock()
    service.db.session.query.return_value.order_by.return_value.limit.return_value.all.return_value = []
    return service


def test_overview_without_states_returns_empty_totals():
    service = _service()

    result = service.evolution_overview()

    assert result == {"items": [], "totals": {"managed": 0, "published": 0}}


def test_llm_budget_blocks_after_daily_limit(monkeypatch):
    calls = {"count": 0}

    class _Redis:
        def incr(self, _key):
            calls["count"] += 1
            return calls["count"]

        def expire(self, *_args):
            return True

    import internal.extension.redis_extension as redis_module

    monkeypatch.setattr(redis_module, "redis_client", _Redis())

    assert AgentEvolutionService._consume_llm_budget("acc-1") is True
    # 预算常量 20；第 21 次应被拒绝（前面已消耗 1 次，这里连续调用 20 次）
    for _ in range(mod.MAX_LLM_DRAFTS_PER_DAY - 1):
        assert AgentEvolutionService._consume_llm_budget("acc-1") is True
    assert AgentEvolutionService._consume_llm_budget("acc-1") is False


def test_llm_budget_without_account_is_allowed():
    assert AgentEvolutionService._consume_llm_budget(None) is True
