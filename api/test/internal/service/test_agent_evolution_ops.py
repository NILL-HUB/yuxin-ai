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


def test_llm_draft_reads_prompt_from_prompt_template(monkeypatch):
    """回归：草稿 prompt 必须走 prompt_template（PromptSyncService）。

    历史缺陷：误用 SystemPromptLibraryService（只读 system_prompts.yaml）拿到空串，
    永远走确定性兜底，导致「已有 App 持续进化」的补丁恒为空。
    """
    service = _service()
    service._consume_llm_budget = lambda _account_id: True
    service._validate_draft = lambda data, cluster, catalog, kbs, **kwargs: data
    captured = {}

    class _Model:
        def invoke(self, prompt):
            captured["prompt"] = prompt
            return SimpleNamespace(content='{"name": "x"}')

    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        classmethod(lambda cls, _key: _Model()),
    )
    monkeypatch.setattr(
        "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
        classmethod(lambda cls, _key, **variables: "PROMPT:" + variables["signature"]),
    )
    cluster = mod.RepeatedTaskCluster(
        signature="sig",
        category="",
        count=3,
        resolved=0,
        failed=0,
        tool_calls=0,
        samples=["sample"],
    )

    assert service._llm_draft(cluster, [], []) == {"name": "x"}
    assert captured["prompt"].startswith("PROMPT:sig")


def test_build_draft_marks_source_to_protect_existing_apps(monkeypatch):
    """兜底草稿只能用于首次建 App；已有 App 的进化必须识别来源并跳过覆盖。"""
    service = _service()
    cluster = mod.RepeatedTaskCluster(
        signature="帮我写咖啡文案",
        category="",
        count=3,
        resolved=0,
        failed=0,
        tool_calls=0,
        samples=["sample"],
    )
    monkeypatch.setattr(service, "_tool_catalog", lambda: [])
    monkeypatch.setattr(service, "_platform_knowledge_bases", lambda: [])

    monkeypatch.setattr(service, "_llm_draft", lambda *_args, **_kwargs: None)
    fallback = service.build_draft(cluster)
    assert fallback is not None
    assert fallback["_draft_source"] == "fallback"

    monkeypatch.setattr(
        service, "_llm_draft", lambda *_args, **_kwargs: {"name": "专用助手"}
    )
    llm_draft = service.build_draft(cluster)
    assert llm_draft is not None
    assert llm_draft["_draft_source"] == "llm"
