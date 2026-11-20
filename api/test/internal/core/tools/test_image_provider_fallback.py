"""图片生成多供应商降级测试（主候选失败 → 次候选）。"""

import importlib

import pytest

from internal.exception import FailException


@pytest.fixture()
def module():
    return importlib.import_module(
        "internal.core.tools.builtin_tools.providers.qwen.qwen_image_text_to_image"
    )


def test_falls_back_to_next_candidate(monkeypatch, module):
    calls = []

    def fake_generate(creds, prompt, **kwargs):
        calls.append(creds["model"])
        if len(calls) == 1:
            raise RuntimeError("primary failed")
        return '{"ok": true}'

    monkeypatch.setattr(module, "_generate_with_credentials", fake_generate)
    monkeypatch.setattr(
        module,
        "_resolve_image_credential_candidates",
        lambda: [
            {"model": "Qwen/Qwen-Image", "api_key": "k", "base_url": "http://a", "provider": "p1"},
            {"model": "MiniMax/MiniMax-H3-Image", "api_key": "k", "base_url": "http://b", "provider": "p2"},
        ],
    )
    assert module._generate_image("一只橘猫") == '{"ok": true}'
    assert calls == ["Qwen/Qwen-Image", "MiniMax/MiniMax-H3-Image"]


def test_raises_when_all_candidates_fail(monkeypatch, module):
    def always_fail(creds, prompt, **kwargs):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(module, "_generate_with_credentials", always_fail)
    monkeypatch.setattr(
        module,
        "_resolve_image_credential_candidates",
        lambda: [{"model": "m1", "api_key": "k", "base_url": "http://a", "provider": "p1"}],
    )
    with pytest.raises(FailException):
        module._generate_image("x")


def test_no_candidates_raises(monkeypatch, module):
    monkeypatch.setattr(module, "_resolve_image_credential_candidates", lambda: [])
    with pytest.raises(FailException):
        module._generate_image("x")


def test_candidates_exclude_edit_models(monkeypatch, module):
    from internal.service.language_model_service import LanguageModelService

    captured = {}

    def fake_list(model_type, include_keywords=(), exclude_keywords=()):
        captured["include"] = include_keywords
        captured["exclude"] = exclude_keywords
        return [{"model": "Qwen/Qwen-Image", "api_key": "k", "base_url": "http://a", "provider": "p"}]

    monkeypatch.setattr(LanguageModelService, "list_provider_credentials", staticmethod(fake_list))
    candidates = module._resolve_image_credential_candidates()
    assert candidates[0]["model"] == "Qwen/Q-Image" or candidates[0]["model"] == "Qwen/Qwen-Image"
    assert "Edit" in captured["exclude"]
    assert "Image" in captured["include"]
