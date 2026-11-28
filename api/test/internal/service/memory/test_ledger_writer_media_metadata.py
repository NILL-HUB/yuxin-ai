"""投影 metadata 的多模态/来源字段透传。

2026-11-28 实测断链：FULL/SUMMARY/DIARY 三条写入路径的投影 payload 都是
手写白名单，`image_urls` / `image_captions` 被静默丢弃——caption 进了正文
（可检索），但命中记忆后拿不到原图。本测试守住 `_media_metadata` 的白名单语义。
"""

from __future__ import annotations

from types import SimpleNamespace

from internal.service.memory.ledger_writer import _media_metadata


def test_extracts_media_and_source_fields():
    event = SimpleNamespace(
        metadata={
            "query": "这张图",
            "answer": "狗",
            "image_urls": ["https://example.com/a.jpg"],
            "image_captions": ["沙滩上的拉布拉多"],
            "audio_urls": ["https://example.com/a.mp3"],
            "audio_transcripts": ["明天下午三点开会"],
            "source_kind": "user_message",
            "fact_confidence": 0.9,
            "valid_from": "2026-11-28T00:00:00+00:00",
        }
    )

    picked = _media_metadata(event)

    assert picked == {
        "image_urls": ["https://example.com/a.jpg"],
        "image_captions": ["沙滩上的拉布拉多"],
        "audio_urls": ["https://example.com/a.mp3"],
        "audio_transcripts": ["明天下午三点开会"],
        "source_kind": "user_message",
        "fact_confidence": 0.9,
        "valid_from": "2026-11-28T00:00:00+00:00",
    }


def test_skips_empty_values_and_non_media_fields():
    event = SimpleNamespace(metadata={"query": "x", "image_urls": [], "image_captions": []})

    assert _media_metadata(event) == {}


def test_missing_metadata_is_safe():
    assert _media_metadata(SimpleNamespace(metadata=None)) == {}
    assert _media_metadata(SimpleNamespace()) == {}
