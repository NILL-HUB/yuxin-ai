"""风格学习纯函数单测（`internal.core.video.ffmpeg_style`）。

覆盖：切点解析、节奏归纳（中位数口径）、画像组装与 Markdown 渲染。
"""

from internal.core.video.ffmpeg_style import (
    build_frame_extract_command,
    build_scene_probe_command,
    build_style_profile,
    classify_cut_density,
    parse_scene_times,
    render_style_profile_markdown,
    summarize_rhythm,
)

_SAMPLE_STDERR = """
[Parsed_metadata_1 @ 0x1] frame:0    pts:251392  pts_time:16.366667
[Parsed_metadata_1 @ 0x1] lavfi.scene_score=0.252184
[Parsed_metadata_1 @ 0x1] frame:1    pts:315904  pts_time:20.566667
[Parsed_metadata_1 @ 0x1] lavfi.scene_score=0.226759
[Parsed_metadata_1 @ 0x1] frame:2    pts:317440  pts_time:20.666667
[Parsed_metadata_1 @ 0x1] lavfi.scene_score=0.252577
"""


def test_scene_probe_command_shape():
    cmd = build_scene_probe_command("ffmpeg", source="/w/ref.mp4", threshold=0.3)
    vf = cmd[cmd.index("-vf") + 1]
    assert "select='gt(scene,0.300)'" in vf
    assert "metadata=print" in vf
    assert "-an" in cmd, "切点检测只看画面，跳过音频解码"
    assert cmd[-1] == "-"


def test_parse_scene_times_dedups_and_sorts():
    times = parse_scene_times(_SAMPLE_STDERR)
    assert times == [16.366667, 20.566667, 20.666667]
    assert parse_scene_times("no metadata here") == []


def test_summarize_rhythm_counts_shots_and_density():
    rhythm = summarize_rhythm([2.0, 4.0, 6.0, 8.0], 10.0)
    assert rhythm["shot_count"] == 5
    assert rhythm["cut_count"] == 4
    assert rhythm["avg_shot_sec"] == 2.0
    assert rhythm["first_shot_sec"] == 2.0
    assert rhythm["cut_density"] == "快"


def test_summarize_rhythm_handles_unknown_duration():
    rhythm = summarize_rhythm([], 0.0)
    assert rhythm["shot_count"] == 1
    assert rhythm["avg_shot_sec"] == 0.0
    assert rhythm["cut_density"] == "未知"


def test_classify_cut_density_boundaries():
    assert classify_cut_density(1.0) == "极快"
    assert classify_cut_density(2.5) == "快"
    assert classify_cut_density(4.0) == "中"
    assert classify_cut_density(9.0) == "慢"


def test_frame_extract_command_pins_single_frame():
    cmd = build_frame_extract_command("ffmpeg", source="/w/ref.mp4", time_sec=3.2, output="/w/f.png")
    assert cmd[cmd.index("-ss") + 1] == "3.200"
    assert cmd[cmd.index("-frames:v") + 1] == "1"
    assert "scale=360:-2" in cmd[cmd.index("-vf") + 1]


def test_build_style_profile_uses_medians_and_mode_aspect():
    """聚合口径：节奏取中位数（不被异常样本带偏）、画幅取众数。"""
    profile = build_style_profile(
        source_link="https://example.com/u/1",
        samples=[
            {"name": "a", "duration": 20.0, "width": 1080, "height": 1920, "fps": 30,
             "avg_shot_sec": 2.0, "shot_count": 10, "cut_density": "快", "loudness_lufs": -14.0},
            {"name": "b", "duration": 22.0, "width": 1080, "height": 1920, "fps": 30,
             "avg_shot_sec": 2.4, "shot_count": 9, "cut_density": "快", "loudness_lufs": -15.0},
            # 异常样本：一条长镜头慢片，不应把整体节奏带偏
            {"name": "c", "duration": 60.0, "width": 1920, "height": 1080, "fps": 25,
             "avg_shot_sec": 30.0, "shot_count": 2, "cut_density": "慢", "loudness_lufs": -20.0},
        ],
        reference_documents=[{"document_id": "d1", "name": "a"}],
    )
    assert profile["sample_count"] == 3
    assert profile["rhythm"]["avg_shot_sec"] == 2.4  # 中位数
    assert profile["rhythm"]["cut_density"] == "快"
    assert profile["format"]["aspect"] == "9:16"     # 众数
    assert profile["format"]["fps"] == 30
    assert profile["audio"]["loudness_lufs"] == -15.0
    assert profile["reference_documents"] == [{"document_id": "d1", "name": "a"}]


def test_render_style_profile_markdown_contains_json_block():
    profile = build_style_profile(
        source_link="https://example.com/u/1",
        samples=[{"name": "a", "duration": 20.0, "width": 1080, "height": 1920,
                  "fps": 30, "avg_shot_sec": 2.0, "shot_count": 10,
                  "cut_density": "快", "loudness_lufs": -14.0}],
    )
    text = render_style_profile_markdown(profile)
    assert "# 剪辑风格画像" in text
    assert "```json" in text, "画像文档必须带 JSON 代码块（供程序化复用）"
    assert '"avg_shot_sec": 2.0' in text
