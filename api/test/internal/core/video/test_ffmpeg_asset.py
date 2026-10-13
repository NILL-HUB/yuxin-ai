"""素材加工命令构造单测（`internal.core.video.ffmpeg_asset`）。

覆盖三类需求的命令正确性与**可读错误**（2026-10-13 实测：delogo 贴边会被 ffmpeg
直接拒绝，必须提前给出「改用 crop」的可读建议，而不是把原始报错甩给用户）。
"""

import pytest

from internal.core.video.ffmpeg_asset import (
    build_clean_command,
    build_extract_audio_command,
    normalize_clean_ops,
    validate_against_frame,
)


def test_crop_delogo_scale_sharpen_chain():
    """完整加工链：crop → delogo → scale(lanczos) → unsharp，一次编码。"""
    ops = normalize_clean_ops(
        {
            "crop": {"bottom": 120, "left": 4},
            "delogo": [{"x": 20, "y": 40, "w": 260, "h": 90}],
            "width": 1080,
            "height": 1920,
            "sharpen": True,
        }
    )
    cmd = build_clean_command(
        "ffmpeg", source="/w/in.mp4", output="/w/out.mp4", ops=ops,
        src_width=1440, src_height=2560,
    )
    vf = cmd[cmd.index("-vf") + 1]
    assert "crop=iw-4-0:ih-0-120:4:0" in vf
    assert "delogo=x=20:y=40:w=260:h=90" in vf
    # 保比例缩放 + 补边（避免硬缩拉伸画面）
    assert "scale=1080:1920:force_original_aspect_ratio=decrease:flags=lanczos" in vf
    assert "pad=1080:1920:(ow-iw)/2:(oh-ih)/2" in vf
    assert "unsharp=5:5:0.8" in vf
    # 素材加工不改声音：音频直接复制，避免无谓的有损重编码
    assert cmd[cmd.index("-c:a") + 1] == "copy"
    assert "-movflags" in cmd


def test_scale_factor_used_when_no_target_size():
    ops = normalize_clean_ops({"scale": 1.5})
    cmd = build_clean_command(
        "ffmpeg", source="/w/in.mp4", output="/w/out.mp4", ops=ops,
        src_width=720, src_height=1280,
    )
    vf = cmd[cmd.index("-vf") + 1]
    assert "scale=iw*1.5000:ih*1.5000:flags=lanczos" in vf


def test_sharpen_only_when_no_resize():
    """不放大时只锐化（放大是重活，非必要不做）。"""
    cmd = build_clean_command(
        "ffmpeg", source="/w/in.mp4", output="/w/out.mp4", ops={},
        src_width=1080, src_height=1920,
    )
    vf = cmd[cmd.index("-vf") + 1]
    assert vf == "unsharp=5:5:0.8"


def test_delogo_touching_edge_is_rejected_with_actionable_message():
    """贴边水印：delogo 做不到（ffmpeg 报 Logo area is outside of the frame）→ 提前拦下。"""
    ops = normalize_clean_ops({"delogo": [{"x": 0, "y": 40, "w": 200, "h": 80}]})
    with pytest.raises(ValueError, match="贴边.*crop"):
        validate_against_frame(ops, src_width=1080, src_height=1920)


def test_delogo_out_of_frame_after_crop_is_rejected():
    ops = normalize_clean_ops(
        # 源 1080x1000、下裁 200 → 画面高 800；水印框 10+800 越界
        {"crop": {"bottom": 200}, "delogo": [{"x": 10, "y": 10, "w": 400, "h": 800}]}
    )
    with pytest.raises(ValueError, match="超出画面"):
        validate_against_frame(ops, src_width=1080, src_height=1000)


def test_crop_too_aggressive_is_rejected():
    ops = normalize_clean_ops({"crop": {"bottom": 1990}})
    with pytest.raises(ValueError, match="裁切过多"):
        validate_against_frame(ops, src_width=1080, src_height=1920)


def test_invalid_ops_shapes_are_rejected():
    with pytest.raises(ValueError, match="delogo\\[0\\].*宽高至少 2"):
        normalize_clean_ops({"delogo": [{"x": 1, "y": 1, "w": 1, "h": 1}]})
    with pytest.raises(ValueError, match="width 与 height 必须成对"):
        normalize_clean_ops({"width": 1080})
    with pytest.raises(ValueError, match="只能给一个"):
        normalize_clean_ops({"width": 1080, "height": 1920, "scale": 2.0})
    with pytest.raises(ValueError, match="scale 需在"):
        normalize_clean_ops({"scale": 9.0})


def test_extract_audio_command_drops_video_and_pins_48k():
    cmd = build_extract_audio_command("ffmpeg", source="/w/in.mp4", output="/w/a.m4a")
    assert "-vn" in cmd
    assert cmd[cmd.index("-ar") + 1] == "48000"
    assert cmd[cmd.index("-c:a") + 1] == "aac"
    assert cmd[-1] == "/w/a.m4a"
