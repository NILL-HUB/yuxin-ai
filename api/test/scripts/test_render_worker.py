"""本机渲染 worker：鉴权、入参校验、渲染调用、错误包装。"""
import json
from pathlib import Path

import pytest

from scripts import render_worker


def test_authorized_accepts_matching_bearer(monkeypatch):
    monkeypatch.setenv("RENDER_WORKER_TOKEN", "secret-token")
    assert render_worker._authorized("Bearer secret-token") is True


def test_authorized_rejects_wrong_token(monkeypatch):
    monkeypatch.setenv("RENDER_WORKER_TOKEN", "secret-token")
    assert render_worker._authorized("Bearer wrong") is False


def test_authorized_rejects_when_token_unset(monkeypatch):
    monkeypatch.delenv("RENDER_WORKER_TOKEN", raising=False)
    assert render_worker._authorized("Bearer anything") is False


def test_validate_payload_requires_segments():
    error = render_worker._validate_payload({"composition": {"duration": 10}})
    assert error is not None
    assert "segments" in error["error"]


def test_validate_payload_requires_composition_dict():
    error = render_worker._validate_payload({"composition": "not-a-dict"})
    assert error is not None
    assert "composition" in error["error"]


def test_validate_payload_accepts_valid():
    payload = {
        "composition": {
            "composition_id": "main",
            "width": 1920,
            "height": 1080,
            "duration": 10.0,
            "segments": [{"start": 0.0, "duration": 10.0, "text": "hi"}],
        }
    }
    assert render_worker._validate_payload(payload) is None


def test_run_render_returns_error_when_env_missing(monkeypatch):
    """缺少 HYPERFRAMES_* 路径时返回可读错误，不抛异常。"""
    for key in (
        "HYPERFRAMES_BROWSER_PATH",
        "HYPERFRAMES_FFMPEG_PATH",
        "HYPERFRAMES_FFPROBE_PATH",
    ):
        monkeypatch.delenv(key, raising=False)
    payload = {
        "composition": {
            "composition_id": "main",
            "width": 1920,
            "height": 1080,
            "duration": 10.0,
            "segments": [{"start": 0.0, "duration": 10.0, "text": "hi"}],
        }
    }
    result = render_worker._run_render(payload)
    assert result["ok"] is False
    assert "HYPERFRAMES" in result["error"]


def test_run_render_invokes_renderer_with_composition(monkeypatch, tmp_path):
    """渲染成功时返回产物字节与落盘路径，并保持与原产物一致。"""
    fake_mp4 = tmp_path / "out.mp4"
    fake_mp4.write_bytes(b"FAKE_MP4_BYTES")
    captured = {}

    def fake_render(composition_spec, *, output_path, settings):
        captured["spec"] = composition_spec
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(fake_mp4.read_bytes())
        return str(output_path)

    monkeypatch.setattr(render_worker, "_render_composition", fake_render)

    payload = {
        "composition": {
            "composition_id": "main",
            "width": 1920,
            "height": 1080,
            "duration": 10.0,
            "segments": [{"start": 0.0, "duration": 10.0, "text": "hi"}],
        },
        "name": "demo",
    }
    result = render_worker._run_render(payload)

    assert result["ok"] is True
    assert result["size_bytes"] == len(b"FAKE_MP4_BYTES")
    assert captured["spec"]["segments"][0]["text"] == "hi"


# ── 超龄残留目录清扫（sweep_stale_work_dirs） ──────────────────────────────
#
# 背景：成功渲染的目录刻意保留待 /artifact 取回后删除；若取回失败或根本没取
# （进程被杀 / 网络中断），用户设备 %TEMP% 下的 hf-local-render-* 会缓慢堆积。
# 故 worker 启动时清扫超龄残留。以下用例锁定安全边界与行为。


def _mk_work_dir(root: Path, name: str, *, age_sec: float, now: float) -> Path:
    """造一个 mtime 为 now-age_sec 的残留目录。"""
    import os as _os

    target = root / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "output.mp4").write_bytes(b"x")
    stamp = now - age_sec
    _os.utime(target, (stamp, stamp))
    return target


def test_sweep_removes_only_aged_render_dirs(tmp_path):
    now = 1_000_000.0
    stale = _mk_work_dir(tmp_path, "hf-local-render-old", age_sec=25 * 3600, now=now)
    fresh = _mk_work_dir(tmp_path, "hf-local-render-new", age_sec=60, now=now)
    # 非渲染目录：即便超龄也不能删（避免误删用户/其他程序的临时数据）
    unrelated = _mk_work_dir(tmp_path, "some-other-temp", age_sec=99 * 3600, now=now)

    removed = render_worker.sweep_stale_work_dirs(
        now=now, ttl_sec=24 * 3600, tmp_root=str(tmp_path)
    )

    assert removed == [str(stale)]
    assert not stale.exists(), "超龄残留目录应被删除"
    assert fresh.exists(), "未超龄目录不应被删除"
    assert unrelated.exists(), "非 hf-local-render- 前缀目录不应被删除"


def test_sweep_ignores_plain_files_with_matching_prefix(tmp_path):
    now = 1_000_000.0
    stray = tmp_path / "hf-local-render-not-a-dir"
    stray.write_text("x", encoding="utf-8")
    import os as _os

    _os.utime(stray, (now - 99 * 3600, now - 99 * 3600))

    removed = render_worker.sweep_stale_work_dirs(
        now=now, ttl_sec=3600, tmp_root=str(tmp_path)
    )

    assert removed == []
    assert stray.exists(), "同名文件不应被清扫逻辑删除"


def test_sweep_returns_empty_for_missing_root(tmp_path):
    missing = tmp_path / "does-not-exist"
    removed = render_worker.sweep_stale_work_dirs(
        now=1_000_000.0, ttl_sec=3600, tmp_root=str(missing)
    )
    assert removed == []


def test_work_dir_ttl_defaults_to_24h(monkeypatch):
    monkeypatch.delenv("RENDER_WORKER_WORK_DIR_TTL_SEC", raising=False)
    assert render_worker._work_dir_ttl_sec() == 24 * 3600


def test_work_dir_ttl_falls_back_on_invalid_value(monkeypatch):
    for bad in ("abc", "0", "-5"):
        monkeypatch.setenv("RENDER_WORKER_WORK_DIR_TTL_SEC", bad)
        assert render_worker._work_dir_ttl_sec() == 24 * 3600, f"{bad} 应回落默认值"


def test_work_dir_ttl_honors_env_override(monkeypatch):
    monkeypatch.setenv("RENDER_WORKER_WORK_DIR_TTL_SEC", "600")
    assert render_worker._work_dir_ttl_sec() == 600


def test_main_sweeps_before_serving(monkeypatch):
    """启动时必须调用清扫，否则残留仍会堆积（接线回归）。"""
    calls = {"swept": 0, "served": 0}

    def _fake_sweep(**kwargs):
        calls["swept"] += 1
        return []

    class _FakeServer:
        def __init__(self, addr, handler):
            pass

        def serve_forever(self):
            calls["served"] += 1
            raise KeyboardInterrupt  # 立即退出，避免阻塞测试

    monkeypatch.setenv("RENDER_WORKER_TOKEN", "tok")
    monkeypatch.setattr(render_worker, "sweep_stale_work_dirs", _fake_sweep)
    monkeypatch.setattr(render_worker, "ThreadingHTTPServer", _FakeServer)
    monkeypatch.setattr("sys.argv", ["render_worker"])

    with pytest.raises(KeyboardInterrupt):
        render_worker.main()

    assert calls["swept"] == 1, "main() 必须在 serve 前执行清扫"
    assert calls["served"] == 1


def test_main_ignores_sweep_failure(monkeypatch):
    """清扫失败不能阻断 worker 启动（否则一个临时目录问题就让渲染全挂）。"""
    served = {"n": 0}

    def _boom(**kwargs):
        raise OSError("permission denied")

    class _FakeServer:
        def __init__(self, addr, handler):
            pass

        def serve_forever(self):
            served["n"] += 1
            raise KeyboardInterrupt

    monkeypatch.setenv("RENDER_WORKER_TOKEN", "tok")
    monkeypatch.setattr(render_worker, "sweep_stale_work_dirs", _boom)
    monkeypatch.setattr(render_worker, "ThreadingHTTPServer", _FakeServer)
    monkeypatch.setattr("sys.argv", ["render_worker"])

    with pytest.raises(KeyboardInterrupt):
        render_worker.main()

    assert served["n"] == 1, "清扫失败仍应继续启动 worker"


# ── /artifact 取回路径校验（两类作业前缀） ─────────────────────────────────
#
# 背景（2026-10-13 实测断链）：/artifact 的路径校验只认渲染前缀，成片精修
# 的工作目录是 hf-local-finish-*，取回被拒「产物路径不在允许范围内」。
# 前缀收敛为单一权威 _WORK_DIR_PREFIXES，以下用例锁定两类作业都被放行、
# 其他目录仍被拒绝。


def test_read_artifact_accepts_render_work_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(render_worker.tempfile, "gettempdir", lambda: str(tmp_path))
    work = tmp_path / render_worker._RENDER_WORK_PREFIX
    work.mkdir()
    output = work / "output.mp4"
    output.write_bytes(b"video-bytes")

    result = render_worker._read_artifact({"path": str(output)})

    assert result["ok"] is True
    assert result["size_bytes"] == len(b"video-bytes")


def test_read_artifact_accepts_finish_work_dir(tmp_path, monkeypatch):
    """成片精修产物（hf-local-finish-）必须能被取回——回归守卫。"""
    monkeypatch.setattr(render_worker.tempfile, "gettempdir", lambda: str(tmp_path))
    work = tmp_path / f"{render_worker._FINISH_WORK_PREFIX}abc123"
    work.mkdir()
    output = work / "output.mp4"
    output.write_bytes(b"finished")

    result = render_worker._read_artifact({"path": str(output)})

    assert result["ok"] is True, result.get("error")
    assert result["name"] == "output.mp4"


def test_read_artifact_rejects_foreign_dir(tmp_path, monkeypatch):
    """非本 worker 工作目录的文件不可读（任意文件读取防护）。"""
    monkeypatch.setattr(render_worker.tempfile, "gettempdir", lambda: str(tmp_path))
    outside = tmp_path / "user-documents"
    outside.mkdir()
    secret = outside / "output.mp4"
    secret.write_bytes(b"secret")

    result = render_worker._read_artifact({"path": str(secret)})

    assert result["ok"] is False
    assert "允许范围" in result["error"]


def test_sweep_removes_aged_finish_dirs(tmp_path):
    """成片精修残留目录同样要被超龄清扫覆盖（否则 %TEMP% 只涨不落）。"""
    now = 1_000_000.0
    stale = _mk_work_dir(tmp_path, f"{render_worker._FINISH_WORK_PREFIX}old", age_sec=25 * 3600, now=now)

    removed = render_worker.sweep_stale_work_dirs(
        now=now, ttl_sec=24 * 3600, tmp_root=str(tmp_path)
    )

    assert removed == [str(stale)]
    assert not stale.exists()


# ── 多产物作业的清理语义（2026-10-13 实测缺陷） ──────────────────────────────
#
# 背景：素材加工同时产出视频与音频，放在同一工作目录。此前 /artifact 取走即清理
# 目录 → 先取视频后，音频随之被删（「产物不存在或已被清理」）。
# 现由调用方通过 cleanup=false 延后清理。


def test_read_artifact_keeps_work_dir_when_cleanup_false(tmp_path, monkeypatch):
    monkeypatch.setattr(render_worker.tempfile, "gettempdir", lambda: str(tmp_path))
    work = tmp_path / f"{render_worker._CLEAN_WORK_PREFIX}multi"
    work.mkdir()
    video = work / "cleaned.mp4"
    audio = work / "audio.m4a"
    video.write_bytes(b"video")
    audio.write_bytes(b"audio")

    first = render_worker._read_artifact({"path": str(video), "cleanup": False})
    assert first["ok"] is True
    assert work.exists(), "cleanup=false 时不得清理工作目录（否则同目录其它产物被删）"
    assert audio.exists()

    second = render_worker._read_artifact({"path": str(audio), "cleanup": True})
    assert second["ok"] is True
    assert not work.exists(), "最后一个产物取走后应清理工作目录"


def test_read_artifact_defaults_to_cleanup(tmp_path, monkeypatch):
    """不传 cleanup 时保持既有语义：取走即清理（单产物作业不受影响）。"""
    monkeypatch.setattr(render_worker.tempfile, "gettempdir", lambda: str(tmp_path))
    work = tmp_path / f"{render_worker._FINISH_WORK_PREFIX}single"
    work.mkdir()
    output = work / "output.mp4"
    output.write_bytes(b"x")

    result = render_worker._read_artifact({"path": str(output)})

    assert result["ok"] is True
    assert not work.exists()


# ── 字幕烧录作业（2026-10-13：烧录下放本机 + 字体自检） ─────────────────────


def test_run_subtitle_validates_payload():
    assert render_worker._run_subtitle({})["error"] == "subtitle 必须是对象"
    assert "source" in render_worker._run_subtitle({"subtitle": {"srt": "x"}})["error"]
    assert "srt" in render_worker._run_subtitle({"subtitle": {"source": "http://x"}})["error"]


def test_subtitle_render_is_visible_detects_silent_no_render(tmp_path, monkeypatch):
    """libass 找不到字体时**不报错**、字幕静默不渲染（产物与源帧逐像素相同）——
    自检必须把它判为「不可见」，从而给出可读错误而不是假成功。"""
    class _Proc:
        returncode = 0

        def __init__(self, output):
            self._output = output

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_run(cmd, **_kw):
        output = cmd[-1]
        # 两次渲染产出**完全相同**的帧 → 模拟「字幕没渲染进去」
        Path(output).write_bytes(b"same-bytes")
        return _Proc(output)

    monkeypatch.setattr(render_worker.subprocess, "run", fake_run)
    assert (
        render_worker._subtitle_render_is_visible(
            "ffmpeg", source="/w/in.mp4", srt_path="/w/s.srt", work_dir=tmp_path
        )
        is False
    )


def test_subtitle_render_is_visible_passes_when_pixels_differ(tmp_path, monkeypatch):
    calls = {"n": 0}

    def fake_run(cmd, **_kw):
        calls["n"] += 1
        Path(cmd[-1]).write_bytes(b"plain" if calls["n"] == 1 else b"burned")
        return type("P", (), {"returncode": 0})()

    monkeypatch.setattr(render_worker.subprocess, "run", fake_run)
    assert (
        render_worker._subtitle_render_is_visible(
            "ffmpeg", source="/w/in.mp4", srt_path="/w/s.srt", work_dir=tmp_path
        )
        is True
    )


def test_worker_dispatch_handles_subtitle_job():
    """作业分流必须认识 subtitle（否则会落到 composition 分支并报 composition 错误）。"""
    import inspect

    source = inspect.getsource(render_worker._Handler.do_POST)
    assert '"subtitle"' in source
    assert "_run_subtitle" in source


# ── 成片作业的画中画/贴纸素材（2026-10-14：覆盖层下放本机） ─────────────────


def test_run_finish_downloads_overlays_and_passes_paths(monkeypatch, tmp_path):
    """plan.overlays 对应的素材必须逐个下载并按序传给 build_finish_command——
    漏传会让「计划里有画中画、成片里没有」静默发生。"""
    monkeypatch.setenv("HYPERFRAMES_FFMPEG_PATH", "ffmpeg")
    monkeypatch.setenv("HYPERFRAMES_FFPROBE_PATH", "ffprobe")

    downloaded: list[str] = []

    def fake_download(url, dest):
        downloaded.append(str(url))
        Path(dest).write_bytes(b"asset")

    monkeypatch.setattr(render_worker, "_download_asset", fake_download)
    monkeypatch.setattr(render_worker, "_measure_loudness", lambda exe, src: -14.0)
    monkeypatch.setattr(render_worker, "_probe_seconds", lambda exe, src: 3.0)

    def fake_normalize_command(exe, *, source, output, clip, width, height, fps,
                               transform_file=None, source_is_image=False,
                               source_has_audio=True):
        return ["ffmpeg", "-y", str(output)]

    import internal.core.video.ffmpeg_finish as ffmpeg_finish_mod
    monkeypatch.setattr(ffmpeg_finish_mod, "build_clip_normalize_command", fake_normalize_command)

    captured: dict = {}

    def fake_finish_command(exe, **kwargs):
        captured.update(kwargs)
        Path(kwargs["output"]).write_bytes(b"FINISHED")
        return ["ffmpeg", "-y", str(kwargs["output"])]

    monkeypatch.setattr(ffmpeg_finish_mod, "build_finish_command", fake_finish_command)
    # 响度测量遍走假 run（stderr 无 JSON → 跳过第二遍归一，保留装配产物）
    def fake_run(cmd, **kw):
        # 归一/装配步骤以「输出文件存在」判定成功——假 run 需落盘占位
        target = str(cmd[-1])
        if not target.startswith("-"):
            Path(target).write_bytes(b"step")
        return type("P", (), {"returncode": 0, "stderr": b""})()

    monkeypatch.setattr(render_worker.subprocess, "run", fake_run)
    monkeypatch.setattr(render_worker, "_probe_dimensions", lambda *a, **k: (1080, 1920), raising=False)

    payload = {
        "finish": {
            "plan": {
                "clips": [{"document_id": "d1", "in_sec": 0, "out_sec": 3}],
                "output": {"width": 1080, "height": 1920, "fps": 30},
                "overlays": [
                    {"document_id": "s1", "start": 0, "end": 2, "width": 240,
                     "anchor": "top_left"},
                ],
            },
            "clips": ["http://x/clip1.mp4"],
            "overlays": ["http://x/sticker.png"],
            "ass": "",
        },
        "name": "overlay-test",
    }
    result = render_worker._run_finish(payload)
    assert result["ok"] is True, result
    assert "http://x/sticker.png" in downloaded
    assert len(captured["overlay_paths"]) == 1
    assert captured["overlay_paths"][0].endswith("overlay-0")


def test_run_finish_without_overlays_passes_empty_list(monkeypatch):
    """无 overlays 的计划：overlay_paths 传空列表（与 plan 长度一致），不报错。"""
    monkeypatch.setenv("HYPERFRAMES_FFMPEG_PATH", "ffmpeg")
    monkeypatch.setenv("HYPERFRAMES_FFPROBE_PATH", "ffprobe")
    monkeypatch.setattr(render_worker, "_download_asset",
                        lambda url, dest: Path(dest).write_bytes(b"asset"))
    monkeypatch.setattr(render_worker, "_measure_loudness", lambda exe, src: -14.0)
    monkeypatch.setattr(render_worker, "_probe_seconds", lambda exe, src: 3.0)
    import internal.core.video.ffmpeg_finish as ffmpeg_finish_mod
    monkeypatch.setattr(
        ffmpeg_finish_mod, "build_clip_normalize_command",
        lambda exe, *, source, output, clip, width, height, fps, transform_file=None,
        source_is_image=False, source_has_audio=True:
        ["ffmpeg", "-y", str(output)],
    )
    captured: dict = {}

    def fake_finish_command(exe, **kwargs):
        captured.update(kwargs)
        Path(kwargs["output"]).write_bytes(b"FIN")
        return ["ffmpeg", "-y", str(kwargs["output"])]

    monkeypatch.setattr(ffmpeg_finish_mod, "build_finish_command", fake_finish_command)
    def fake_run(cmd, **kw):
        # 归一/装配步骤以「输出文件存在」判定成功——假 run 需落盘占位
        target = str(cmd[-1])
        if not target.startswith("-"):
            Path(target).write_bytes(b"step")
        return type("P", (), {"returncode": 0, "stderr": b""})()

    monkeypatch.setattr(render_worker.subprocess, "run", fake_run)
    payload = {
        "finish": {
            "plan": {
                "clips": [{"document_id": "d1", "in_sec": 0, "out_sec": 3}],
                "output": {"width": 1080, "height": 1920, "fps": 30},
            },
            "clips": ["http://x/clip1.mp4"],
            "ass": "",
        },
    }
    result = render_worker._run_finish(payload)
    assert result["ok"] is True, result
    assert captured["overlay_paths"] == []


# ── 图片（静帧）素材：归一必须循环铺满 + 补静音（2026-11 真机缺陷守卫） ──────


def test_probe_has_audio_reads_ffprobe_stdout(monkeypatch):
    monkeypatch.setattr(
        render_worker.subprocess, "run",
        lambda cmd, **kw: type("P", (), {"returncode": 0, "stdout": "0\n"})(),
    )
    assert render_worker._probe_has_audio("ffprobe", "x.mp4") is True
    monkeypatch.setattr(
        render_worker.subprocess, "run",
        lambda cmd, **kw: type("P", (), {"returncode": 0, "stdout": ""})(),
    )
    assert render_worker._probe_has_audio("ffprobe", "x.mp4") is False


def test_probe_has_audio_defaults_true_on_failure(monkeypatch):
    monkeypatch.setattr(
        render_worker.subprocess, "run",
        lambda cmd, **kw: type("P", (), {"returncode": 1, "stdout": ""})(),
    )
    assert render_worker._probe_has_audio("ffprobe", "x.mp4") is True


def test_run_finish_marks_image_clip_and_skips_loudness(monkeypatch):
    """plan.clip.source_kind=image 必须传到归一命令（source_is_image），
    且不做响度测量/防抖（静帧无音轨、无运动）。"""
    monkeypatch.setenv("HYPERFRAMES_FFMPEG_PATH", "ffmpeg")
    monkeypatch.setenv("HYPERFRAMES_FFPROBE_PATH", "ffprobe")
    monkeypatch.setattr(render_worker, "_download_asset",
                        lambda url, dest: Path(dest).write_bytes(b"asset"))
    monkeypatch.setattr(render_worker, "_probe_seconds", lambda exe, src: 15.0)
    loudness_calls: list[str] = []
    monkeypatch.setattr(
        render_worker, "_measure_loudness",
        lambda exe, src: loudness_calls.append(src) or -14.0,
    )

    captured: dict = {}

    def fake_normalize_command(exe, *, source, output, clip, width, height, fps,
                               transform_file=None, source_is_image=False,
                               source_has_audio=True):
        captured.update(
            source_is_image=source_is_image, source_has_audio=source_has_audio,
            transform_file=transform_file,
        )
        return ["ffmpeg", "-y", str(output)]

    import internal.core.video.ffmpeg_finish as ffmpeg_finish_mod
    monkeypatch.setattr(ffmpeg_finish_mod, "build_clip_normalize_command", fake_normalize_command)

    def fake_finish_command(exe, **kwargs):
        Path(kwargs["output"]).write_bytes(b"FIN")
        return ["ffmpeg", "-y", str(kwargs["output"])]

    monkeypatch.setattr(ffmpeg_finish_mod, "build_finish_command", fake_finish_command)

    def fake_run(cmd, **kw):
        target = str(cmd[-1])
        if not target.startswith("-"):
            Path(target).write_bytes(b"step")
        return type("P", (), {"returncode": 0, "stderr": b""})()

    monkeypatch.setattr(render_worker.subprocess, "run", fake_run)
    payload = {
        "finish": {
            "plan": {
                "clips": [{"document_id": "img", "in_sec": 0, "out_sec": 15,
                           "source_kind": "image", "stabilize": True}],
                "output": {"width": 1080, "height": 1920, "fps": 30},
            },
            "clips": ["http://x/card.png"],
            "ass": "",
        },
    }
    result = render_worker._run_finish(payload)
    assert result["ok"] is True, result
    assert captured["source_is_image"] is True
    assert captured["source_has_audio"] is False
    assert captured["transform_file"] is None
    assert loudness_calls == []  # 图片不测响度
