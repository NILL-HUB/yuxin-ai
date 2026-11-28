"""日记摘要保留图片描述（纯提问带图轮次走日记路径）。

2026-11-28 实测：纯提问（「这张图里是什么」）被编码策略判成日记，
summary 只有「用户问过：…」，图片 caption 丢失 → 用户换说法问就召不回。
"""

from __future__ import annotations

from internal.service.memory.memory_write_service import _diary_summary


def test_no_caption_keeps_original_format():
    assert _diary_summary("今天天气怎么样", "晴") == "用户问过：今天天气怎么样"


def test_caption_appended():
    summary = _diary_summary(
        "这张图里是什么",
        "一只狗",
        ["夕阳下沙滩上，女子与拉布拉多击掌"],
    )

    assert summary.startswith("用户问过：这张图里是什么")
    assert "[图片] 夕阳下沙滩上，女子与拉布拉多击掌" in summary


def test_caption_limited_and_blank_skipped():
    summary = _diary_summary(
        "看图",
        "好",
        [" ", "图一", "图二", "图三", "图四"],
    )

    assert "[图片] 图一；图二；图三" in summary
    assert "图四" not in summary


def test_voice_transcript_appended():
    summary = _diary_summary(
        "听一下这段录音",
        "收到",
        None,
        ["明天下午三点开会，记得带合同"],
    )

    assert summary.startswith("用户问过：听一下这段录音")
    assert "[语音] 明天下午三点开会，记得带合同" in summary


def test_caption_and_voice_both_kept():
    summary = _diary_summary("看图并听录音", "好", ["一张沙滩照片"], ["明天开会"])

    assert "[图片] 一张沙滩照片" in summary
    assert "[语音] 明天开会" in summary


def test_empty_query_falls_back_to_answer():
    assert _diary_summary("", "只说了这句话") == "只说了这句话"
