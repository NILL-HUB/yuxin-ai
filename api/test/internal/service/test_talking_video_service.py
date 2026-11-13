"""TalkingVideoService 纯逻辑单测（分段 / 字幕时间轴 / 通道与音色；不触外网与存储）。"""
import pytest

from internal.exception import ValidateErrorException
from internal.service.talking_video_service import (
    _MAX_SEGMENT_CHARS,
    TalkingVideoService,
)


def test_split_script_merges_sentences_to_limit():
    segments = TalkingVideoService._split_script("你好。今天聊聊抄经。")
    assert segments == ["你好。今天聊聊抄经。"]
    assert len(segments[0]) <= _MAX_SEGMENT_CHARS


def test_split_script_hard_cuts_long_sentence():
    text = "这是一段没有任何标点而且特别特别长的口播文稿内容需要被硬切"
    segments = TalkingVideoService._split_script(text)
    assert len(segments) >= 2
    assert all(len(item) <= _MAX_SEGMENT_CHARS for item in segments)
    assert "".join(segments) == text


def test_split_script_strips_whitespace_and_empty():
    assert TalkingVideoService._split_script("  \n ") == []
    segments = TalkingVideoService._split_script("第一句。\n第二句！")
    assert segments == ["第一句。第二句！"]


def test_build_cues_accumulates_durations():
    service = TalkingVideoService()
    cues = service._build_cues(
        [
            {"text": "第一句。", "duration": 1.5},
            {"text": "第二句。", "duration": 2.25},
        ]
    )
    assert cues[0] == {
        "start": 0.0,
        "end": 1.5,
        "text": "第一句。",
        "role": "subtitle",
    }
    assert cues[1]["start"] == 1.5
    assert cues[1]["end"] == 3.75


class _FakeWorkAI:
    def __init__(self, configured: bool):
        self.configured = configured

    def is_configured(self) -> bool:
        return self.configured


class _FakeBailian:
    def __init__(self, api_key: str):
        self.api_key = api_key

    def _resolve_api_key(self) -> str:
        return self.api_key


def test_auto_provider_prefers_workai_then_bailian():
    service = TalkingVideoService()
    service.workai_service = _FakeWorkAI(True)
    service.bailian_service = _FakeBailian("bailian-key")
    assert service._resolve_provider("auto") == "workai"

    service.workai_service = _FakeWorkAI(False)
    assert service._resolve_provider("auto") == "bailian"

    service.bailian_service = _FakeBailian("")
    with pytest.raises(Exception) as excinfo:
        service._resolve_provider("auto")
    assert "凭证" in str(excinfo.value)


def test_explicit_provider_and_invalid_provider():
    service = TalkingVideoService()
    assert service._resolve_provider("workai") == "workai"
    assert service._resolve_provider("bailian") == "bailian"
    with pytest.raises(ValidateErrorException):
        service._resolve_provider("other")


def test_workai_voice_defaults_and_validation():
    assert TalkingVideoService._resolve_workai_voice("") == "yunxuan"
    assert TalkingVideoService._resolve_workai_voice("alex") == "yunxuan"
    assert TalkingVideoService._resolve_workai_voice("xiaoling") == "xiaoling"
    with pytest.raises(ValidateErrorException):
        TalkingVideoService._resolve_workai_voice("nova")


def test_estimate_cues_splits_duration_by_text_length():
    service = TalkingVideoService()
    cues = service._estimate_cues("第一句。第二句。", 4.0)
    assert cues[0]["start"] == 0.0
    assert cues[-1]["end"] == 4.0
    assert all(cue["end"] > cue["start"] for cue in cues)


def test_prepare_lipsync_video_keeps_unsigned_url():
    url, temp_key = TalkingVideoService._prepare_lipsync_video(
        "https://cdn.example.com/videos/demo.mp4"
    )

    assert url == "https://cdn.example.com/videos/demo.mp4"
    assert temp_key == ""


def test_prepare_lipsync_video_publicizes_presigned_url(monkeypatch):
    captured = {}

    def _fake_copy(key: str):
        captured["key"] = key
        return "https://cos.example.com/tmp-public/x.mp4", "tmp-public/x.mp4"

    from internal.service.cos_service import CosService

    monkeypatch.setattr(
        CosService, "create_public_temp_copy", staticmethod(_fake_copy)
    )

    url, temp_key = TalkingVideoService._prepare_lipsync_video(
        "https://cos.example.com/2026/01/01/demo.mp4?q-signature=abc"
    )

    assert captured["key"] == "2026/01/01/demo.mp4"
    assert url == "https://cos.example.com/tmp-public/x.mp4"
    assert temp_key == "tmp-public/x.mp4"
