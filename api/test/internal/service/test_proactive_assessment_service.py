"""主动事件模型研判：accept/ignore/unavailable 与失败降级。"""
from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service.proactive_assessment_service import (
    ProactiveAssessmentResult,
    ProactiveAssessmentService,
)


def _item(**overrides):
    base = dict(
        id="f1",
        owner_account_id="a1",
        kind="insight",
        title="发现一个机会",
        summary="可以试试",
        reason="与你的目标相关",
        payload={"confidence": 0.5},
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _service():
    service = ProactiveAssessmentService.__new__(ProactiveAssessmentService)
    service.db = MagicMock()
    return service


class _Structured:
    def __init__(self, result):
        self.result = result
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return self.result


def test_accept_is_returned(monkeypatch):
    service = _service()
    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        classmethod(lambda cls, key: MagicMock()),
    )
    monkeypatch.setattr(
        "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
        staticmethod(lambda key, **kwargs: "研判 {event}"),
    )
    structured = _Structured(
        ProactiveAssessmentResult(
            action="accept", confidence=0.82, reason_code="relevant", user_value="去看看"
        )
    )
    monkeypatch.setattr(
        "internal.lib.structured_output.with_structured_output_fallback",
        lambda model, schema: structured,
    )
    monkeypatch.setattr(
        "internal.service.proactive_feed_service.ProactiveFeedService.trust_stats",
        lambda self, account_id, days=30: {},
    )

    verdict = service.assess(_item(), level="opportunities")

    assert verdict.action == "accept"
    assert verdict.confidence == 0.82
    assert structured.prompts


def test_missing_prompt_returns_unavailable(monkeypatch):
    service = _service()
    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        classmethod(lambda cls, key: MagicMock()),
    )
    monkeypatch.setattr(
        "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
        staticmethod(lambda key, **kwargs: None),
    )

    verdict = service.assess(_item(), level="opportunities")

    assert verdict.action == "unavailable"
    assert verdict.error == "prompt_missing"


def test_model_unavailable_returns_unavailable(monkeypatch):
    service = _service()

    def _raise(cls, key):
        raise RuntimeError("no model")

    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        classmethod(_raise),
    )

    verdict = service.assess(_item(), level="opportunities")

    assert verdict.action == "unavailable"
    assert "model" in verdict.error.lower() or "no model" in verdict.error.lower()
