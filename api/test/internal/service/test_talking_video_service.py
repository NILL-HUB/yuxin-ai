"""TalkingVideoService 纯逻辑单测（分段 / 字幕时间轴；不触百炼与存储）。"""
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
