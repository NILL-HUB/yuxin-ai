"""视频镜头切点检测（ffmpeg scene filter）单测：解析、过滤与 fail-open。"""

from internal.core.vision import vision_invoke


def test_detect_scene_cuts_parses_ffmpeg_stderr_and_filters_range(monkeypatch):
    monkeypatch.setattr(vision_invoke, "_resolve_ffmpeg_exe", lambda: "ffmpeg")
    monkeypatch.setattr(vision_invoke, "probe_duration_sec", lambda _p: 10.0)
    captured = {}

    class _Result:
        stderr = "pts_time:0.000\npts_time:2.500\npts_time:5.100\npts_time:12.000\n"

    def _fake_run(cmd, **_kwargs):
        captured["cmd"] = cmd
        return _Result()

    monkeypatch.setattr(vision_invoke, "_run_process", _fake_run)

    cuts = vision_invoke.detect_scene_cuts("/tmp/v.mp4")

    assert cuts == [2.5, 5.1]
    assert any("scene" in part for part in captured["cmd"])


def test_detect_scene_cuts_returns_empty_on_failure(monkeypatch):
    monkeypatch.setattr(vision_invoke, "_resolve_ffmpeg_exe", lambda: "ffmpeg")

    def _raise(*_a, **_kw):
        raise RuntimeError("ffmpeg boom")

    monkeypatch.setattr(vision_invoke, "_run_process", _raise)
    assert vision_invoke.detect_scene_cuts("/tmp/v.mp4") == []
