"""按能力场景选模型（`capabilities` 里的 `scene:*` 结构化标识）。

## 问题（2026-12-02 用户反馈）

工具要按「模型能做什么」适配调用（生图 / 图片编辑 / PSD 源文件 / 透明背景…），
但 `capabilities` 此前只有自由中文标签：

```
文生图 / 图片生成 / 图片编辑 / 图生图 / 交互编辑 / 图层拆分 / 多参考图 ...
```

19 个标签语义大量重叠，**没有一个能被程序判定**。于是工具只能靠 `model_name`
子串猜：

```python
list_provider_credentials("image_generation",
                          include_keywords=("Image",),
                          exclude_keywords=("Edit",))   # ← 靠名字猜
```

模型命名各供应商不一致（`gpt-image-2/edit`、`Qwen-Image-Edit-2509`、
`doubao-seedream-5-5`…），这套猜法必然漏/误。

## 修法

`capabilities` 与中文标签**并存**结构化标识：

```json
["文生图", "透明背景", "scene:text_to_image", "scene:transparent"]
```

`list_provider_credentials(..., scenes=("text_to_image",))` 按标识过滤；
未声明任何 `scene:*` 的模型**不参与**（fail-closed，宁缺勿错配）。
"""
from types import SimpleNamespace

import pytest

from internal.service.language_model_service import LanguageModelService


def _model(name="m1", caps=None):
    return SimpleNamespace(
        id="id-1", model_name=name, capabilities=caps or [], provider="p", model_type="image_generation"
    )


class TestExtractScenes:
    def test_extracts_scene_tokens(self):
        m = _model(caps=["文生图", "透明背景", "scene:text_to_image", "scene:transparent"])
        assert LanguageModelService._extract_model_scenes(m) == {"text_to_image", "transparent"}

    def test_case_insensitive(self):
        m = _model(caps=["SCENE:Text_To_Image", "Scene:Image_Edit"])
        assert LanguageModelService._extract_model_scenes(m) == {"text_to_image", "image_edit"}

    def test_ignores_plain_chinese_labels(self):
        """纯中文标签不是场景标识（不能靠它们判定能力）。"""
        m = _model(caps=["文生图", "图片编辑", "图层拆分"])
        assert LanguageModelService._extract_model_scenes(m) == set()

    def test_empty_and_malformed(self):
        assert LanguageModelService._extract_model_scenes(_model(caps=[])) == set()
        assert LanguageModelService._extract_model_scenes(_model(caps=None)) == set()
        assert LanguageModelService._extract_model_scenes(
            SimpleNamespace(model_name="x", capabilities="not-a-list")
        ) == set()

    def test_ignores_empty_scene_name(self):
        m = _model(caps=["scene:", "scene:  "])
        assert LanguageModelService._extract_model_scenes(m) == set()


class TestSceneFilterMatching:
    """过滤语义：OR（默认）/ AND（match_all_scenes）。"""

    @staticmethod
    def _match(caps, wanted, match_all=False):
        m = _model(caps=caps)
        got = LanguageModelService._extract_model_scenes(m)
        if not got:
            return False
        wanted = {w.lower() for w in wanted}
        if match_all:
            return wanted.issubset(got)
        return bool(wanted & got)

    def test_or_semantics(self):
        caps = ["scene:text_to_image"]
        assert self._match(caps, ["text_to_image", "image_edit"]) is True
        assert self._match(caps, ["image_edit"]) is False

    def test_and_semantics(self):
        caps = ["scene:image_edit", "scene:transparent"]
        assert self._match(caps, ["image_edit", "transparent"], match_all=True) is True
        assert self._match(caps, ["image_edit", "layer_split"], match_all=True) is False

    def test_model_without_scenes_never_matches(self):
        """fail-closed：没声明 scene 的模型不参与，即使中文标签看起来支持。"""
        assert self._match(["文生图"], ["text_to_image"]) is False


class TestKnownScenes:
    def test_known_scenes_cover_user_reported_cases(self):
        """用户明确提到的场景必须在枚举里。"""
        img = LanguageModelService.KNOWN_SCENES["image_generation"]
        for scene in ("text_to_image", "image_edit", "layer_split"):
            assert scene in img, f"图片场景必须含 {scene}"

    def test_audio_scenes(self):
        tts = LanguageModelService.KNOWN_SCENES["tts"]
        for scene in ("text_to_audio", "video_dub", "audio_track_split"):
            assert scene in tts


class TestSignature:
    def test_list_provider_credentials_accepts_scenes(self):
        import inspect

        sig = inspect.signature(LanguageModelService.list_provider_credentials)
        assert "scenes" in sig.parameters
        assert "match_all_scenes" in sig.parameters

    def test_db_method_accepts_scenes(self):
        import inspect

        sig = inspect.signature(LanguageModelService._list_provider_credentials_from_db)
        assert "scenes" in sig.parameters

    def test_filter_applied_before_dedup(self):
        """scene 过滤必须在加入 seen 之前执行（否则同名模型会被先占用）。"""
        import inspect

        src = inspect.getsource(LanguageModelService._list_provider_credentials_from_db)
        scene_idx = src.index("if scenes:")
        seen_idx = src.index("if model_name in seen:")
        assert scene_idx < seen_idx
