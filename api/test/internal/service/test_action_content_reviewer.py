"""独立内容审查：prompt 必须从 prompt_template（YAML seed）读取。"""
from types import SimpleNamespace
from unittest.mock import MagicMock

from internal.service.action_content_reviewer import ActionContentReviewer


class _FakeModel:
    def __init__(self, payload: str):
        self.payload = payload
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return SimpleNamespace(content=self.payload)


def test_review_uses_prompt_sync_template(monkeypatch):
    model = _FakeModel('{"risk": "low", "categories": [], "reason": "ok"}')
    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        classmethod(lambda cls, key: model),
    )
    prompts = []

    def _get_prompt(key, **kwargs):
        prompts.append((key, kwargs))
        return f"审查：{kwargs['user_query']} / {kwargs['content']}"

    monkeypatch.setattr(
        "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
        staticmethod(_get_prompt),
    )

    verdict = ActionContentReviewer().review(
        user_query="发一条周报", content="本周完成 3 项", tool_name="send_email"
    )

    assert verdict is not None
    assert verdict.risk == "low"
    assert prompts[0][0] == "action_content_review_prompt"
    assert "发一条周报" in model.prompts[0]
    assert "本周完成 3 项" in model.prompts[0]


def test_missing_prompt_fails_closed(monkeypatch):
    model = _FakeModel('{"risk": "low"}')
    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        classmethod(lambda cls, key: model),
    )
    monkeypatch.setattr(
        "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
        staticmethod(lambda key, **kwargs: None),
    )

    assert ActionContentReviewer().review(user_query="q", content="c", tool_name="send_email") is None
    assert model.prompts == []
