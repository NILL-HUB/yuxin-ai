"""知识库查询扩展（rewrite / HyDE）单测：规范化、未绑定跳过与异常 fail-open。"""

from types import SimpleNamespace

from internal.service import knowledge_query_rewriter as mod
from internal.service.knowledge_query_rewriter import KnowledgeQueryRewriter


def test_available_follows_feature_switch(monkeypatch):
    class _FeatureService:
        def __init__(self, enabled):
            self.enabled = enabled

        def is_feature_enabled(self, _key):
            return self.enabled

    import app.http.module as module

    monkeypatch.setattr(module.injector, "get", lambda _cls: _FeatureService(False))
    assert KnowledgeQueryRewriter.available() is False

    monkeypatch.setattr(module.injector, "get", lambda _cls: _FeatureService(True))
    assert KnowledgeQueryRewriter.available() is True


def test_rewrite_normalizes_first_line_and_rejects_noop(monkeypatch):
    captured = {}

    class _Model:
        def __init__(self, text):
            self.text = text

        def invoke(self, prompt):
            captured["prompt"] = prompt
            return SimpleNamespace(content=self.text)

    monkeypatch.setattr(
        "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
        staticmethod(lambda key, **kw: f"{key}:{kw.get('query')}"),
    )
    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        staticmethod(lambda _key: _Model("「上次那个产品卖点视频」\n解释行")),
    )
    rewriter = KnowledgeQueryRewriter()

    assert rewriter.rewrite("那个卖点视频") == "上次那个产品卖点视频"
    assert "knowledge_query_rewrite" in captured["prompt"]

    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        staticmethod(lambda _key: _Model("那个卖点视频？")),
    )
    assert rewriter.rewrite("那个卖点视频") is None


def test_hyde_returns_bounded_passage_and_fail_open(monkeypatch):
    class _Model:
        def __init__(self, text, error=None):
            self.text = text
            self.error = error

        def invoke(self, _prompt):
            if self.error:
                raise RuntimeError("boom")
            return SimpleNamespace(content=self.text)

    monkeypatch.setattr(
        "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
        staticmethod(lambda key, **kw: f"{key}:{kw.get('query')}"),
    )
    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        staticmethod(
            lambda _key: _Model(
                "这是一段关于产品卖点介绍与核心优势的假设性资料说明，用于知识库语义检索扩展。"
            )
        ),
    )
    rewriter = KnowledgeQueryRewriter()
    passage = rewriter.hyde("产品卖点")
    assert passage and "产品卖点介绍" in passage

    monkeypatch.setattr(
        "internal.service.language_model_service.LanguageModelService.get_feature_model",
        staticmethod(lambda _key: _Model("", error=RuntimeError("down"))),
    )
    assert rewriter.hyde("产品卖点") is None
