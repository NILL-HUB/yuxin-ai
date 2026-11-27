"""多模态记忆：图片 caption 的限制、降级与正文拼装。"""

import pytest

from internal.service.memory import media_caption_service as mod


@pytest.fixture()
def _mock_vision(monkeypatch):
    calls: list[tuple[str, str]] = []

    def _fake_resolve(url: str) -> str:
        return f"data:{url}"

    def _fake_invoke(uri: str, prompt: str) -> str:
        calls.append((uri, prompt))
        if "bad" in uri:
            raise RuntimeError("vision down")
        return "一张北欧风装修效果图，白墙木地板"

    import importlib

    va = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.vision_tools.vision_analyze"
    )
    import internal.core.vision.vision_invoke as vi

    monkeypatch.setattr(va, "_resolve_image_data_uri", _fake_resolve)
    monkeypatch.setattr(vi, "invoke_vision_model", _fake_invoke)
    return calls


def test_captions_limit_failure_and_order(_mock_vision):
    captions = mod.MediaCaptionService().captions(
        ["a.png", "bad.png", "c.png", "d.png"]
    )

    assert captions == [
        "一张北欧风装修效果图，白墙木地板",
        "一张北欧风装修效果图，白墙木地板",
    ]
    # 最多 3 张进入视觉模型；下载/模型失败只跳过该图
    assert [uri for uri, _ in _mock_vision] == [
        "data:a.png",
        "data:bad.png",
        "data:c.png",
    ]
    assert "记忆检索" in _mock_vision[0][1]


def test_captions_empty_input():
    assert mod.MediaCaptionService().captions(None) == []
    assert mod.MediaCaptionService().captions([]) == []


def test_build_content_with_and_without_captions():
    service = mod.MediaCaptionService()

    with_caption = service.build_content("看这张图", "好看", ["北欧风"], 1)
    assert "看这张图" in with_caption
    assert "[图片] 北欧风" in with_caption

    degraded = service.build_content("看这张图", "好看", [], 2)
    assert "用户发送了 2 张图片" in degraded

    plain = service.build_content("你好", "在", [], 0)
    assert plain == "User: 你好\nAssistant: 在"
