"""video_deconstruct 参考视频拆解工具单测（mock 设备 worker）。

覆盖：脚本构造（URL/本机路径/参数转义）、精准模式默认值（VLM + 包装层）、
后台任务默认路径（预检 + task_id 返回）、预检失败给出安装/ffmpeg 指引、
前台模式成功与超时可读化、超时裁剪。
"""

import json
from unittest.mock import patch

from internal.core.tools.builtin_tools.providers.host_os.video_deconstruct import (
    VideoDeconstructTool,
    _build_command,
)

MODULE = "internal.core.tools.builtin_tools.providers.host_os.video_deconstruct"


def test_build_command_for_url_downloads_and_decomposes():
    script, kind = _build_command(
        video="https://example.com/a.mp4", run_dir="$HOME/yujianwo-rea/abc", lang="zh"
    )
    assert kind == "url"
    assert "curl -L --fail" in script
    assert "rea-video decompose" in script
    assert "--lang zh" in script
    assert "head -c 4000" in script


def test_build_command_for_local_path_skips_download():
    script, kind = _build_command(
        video="/d/videos/ref.mp4", run_dir="$HOME/yujianwo-rea/abc", lang="en"
    )
    assert kind == "path"
    assert "curl" not in script
    assert "--lang en" in script


def test_build_command_quotes_untrusted_video_value():
    script, _ = _build_command(
        video="https://example.com/a.mp4'; rm -rf ~; echo '", run_dir="$HOME/x", lang="zh"
    )
    # 注入片段必须被单引号包裹成字面量，而不是可执行命令
    assert "'\"'\"'" in script
    assert "a.mp4'; rm" not in script


def test_build_command_defaults_enable_packaging_and_job_timeout():
    """精准模式默认：包装层开（字幕时间轴），内层 timeout 用任务预算而不是 280。"""
    script, _ = _build_command(
        video="/d/videos/ref.mp4", run_dir="$HOME/x", lang="zh", job_timeout=1800
    )
    assert "--no-packaging" not in script
    assert "timeout 1800 rea-video" in script


def test_build_command_defaults_to_no_whole_video():
    """整片判定默认关：它把整段视频发给 VLM（qwen 对视频片段 400 并按次重试）。"""
    script, _ = _build_command(video="/d/videos/ref.mp4", run_dir="$HOME/x", lang="zh")
    assert "--no-whole" in script

    script2, _ = _build_command(
        video="/d/videos/ref.mp4", run_dir="$HOME/x", lang="zh", whole=True
    )
    assert "--no-whole" not in script2


def test_build_command_can_disable_packaging():
    script, _ = _build_command(
        video="/d/videos/ref.mp4", run_dir="$HOME/x", lang="zh", packaging=False
    )
    assert "--no-packaging" in script


def test_build_command_injects_vlm_env_without_plain_key():
    script, _ = _build_command(
        video="/d/videos/ref.mp4",
        run_dir="$HOME/x",
        lang="zh",
        vlm_env={
            "REA_VLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "REA_VLM_API_KEY": "sk-secret-123",
            "REA_VLM_MODEL": "qwen3.8-omni-flash",
        },
    )
    assert "--vlm" in script
    assert "--max-vlm-shots 12" in script
    assert ".rea_env" in script
    # key 不进命令行明文
    assert "sk-secret-123" not in script


def test_run_rejects_empty_video():
    tool = VideoDeconstructTool(requester="acc-1")
    data = json.loads(tool._run(video=""))
    assert data["ok"] is False
    assert "不能为空" in data["error"]


def test_background_mode_prechecks_then_returns_task_id():
    """默认走后台：预检通过后启动后台任务并立即返回 task_id。"""
    tool = VideoDeconstructTool(requester="acc-1")
    started_calls = []

    def fake_worker(payload, **kwargs):
        if kwargs.get("purpose") == "/exec":
            return {"ok": True, "stdout": "__REA_READY__", "exit_code": 0}
        raise AssertionError("background 模式不应走前台 /exec 执行拆解")

    def fake_start(payload, **kwargs):
        started_calls.append(payload)
        return {"ok": True, "background": True, "task_id": "t-123", "status": "running"}

    with patch(MODULE + ".call_host_worker", side_effect=fake_worker), patch(
        MODULE + ".start_background_job", side_effect=fake_start
    ), patch(
        MODULE + "._resolve_vlm_env",
        return_value={"REA_VLM_BASE_URL": "u", "REA_VLM_API_KEY": "k", "REA_VLM_MODEL": "m"},
    ):
        data = json.loads(tool._run(video="https://example.com/a.mp4"))

    assert data["ok"] is True
    assert data["background"] is True
    assert data["task_id"] == "t-123"
    assert data["vlm"] is True
    assert data["packaging"] is True
    # 后台任务的 timeout 是任务级预算（默认 3600），不是前台 280
    assert started_calls and started_calls[0]["timeout_seconds"] == 3600
    assert "--vlm" in started_calls[0]["command"]


def test_background_mode_returns_install_hint_before_starting():
    tool = VideoDeconstructTool(requester="acc-1")
    with patch(
        MODULE + ".call_host_worker",
        return_value={"ok": True, "stdout": "__REA_VIDEO_MISSING__", "exit_code": 3},
    ), patch(MODULE + ".start_background_job") as start:
        data = json.loads(tool._run(video="https://example.com/a.mp4"))
    assert data["ok"] is False
    assert data["needs_install"] is True
    assert "pip install" in data["error"]
    start.assert_not_called()


def test_background_mode_returns_ffmpeg_hint():
    tool = VideoDeconstructTool(requester="acc-1")
    with patch(
        MODULE + ".call_host_worker",
        return_value={"ok": True, "stdout": "__FFMPEG_MISSING__", "exit_code": 3},
    ), patch(MODULE + ".start_background_job") as start:
        data = json.loads(tool._run(video="https://example.com/a.mp4"))
    assert data["ok"] is False
    assert data["needs_ffmpeg"] is True
    assert "ffmpeg" in data["error"]
    start.assert_not_called()


def test_foreground_mode_returns_video_md():
    tool = VideoDeconstructTool(requester="acc-1")
    with patch(
        MODULE + ".call_host_worker",
        return_value={"ok": True, "stdout": "# VIDEO.md\n1. 实拍 2. AI", "exit_code": 0},
    ):
        data = json.loads(tool._run(video="https://example.com/a.mp4", background=False))
    assert data["ok"] is True
    assert data["background"] is False
    assert data["out_dir"].startswith("$HOME/yujianwo-rea/")
    assert data["video_md"].startswith("# VIDEO.md")


def test_foreground_mode_timeout_points_to_background():
    tool = VideoDeconstructTool(requester="acc-1")
    with patch(
        MODULE + ".call_host_worker",
        return_value={
            "ok": True,
            "stdout": "__REA_FAILED__\nVLM attempt 1 failed\n__REA_TIMEOUT__",
            "exit_code": 4,
        },
    ):
        data = json.loads(tool._run(video="/d/videos/ref.mp4", background=False))
    assert data["ok"] is False
    assert "超时" in data["error"]
    assert "background=true" in data["hint"]
    assert "__REA_TIMEOUT__" not in data["detail"]


def test_foreground_timeout_is_clamped_to_request_limit():
    tool = VideoDeconstructTool(requester="acc-1")
    captured = {}

    def fake_worker(payload, **kwargs):
        captured["timeout"] = payload.get("timeout_seconds")
        return {"ok": True, "stdout": "# VIDEO.md", "exit_code": 0}

    with patch(MODULE + ".call_host_worker", side_effect=fake_worker):
        json.loads(tool._run(video="/d/videos/ref.mp4", background=False, timeout_seconds=9999))
    assert captured["timeout"] == 290


def test_background_timeout_is_clamped_to_hard_ceiling():
    tool = VideoDeconstructTool(requester="acc-1")
    captured = {}

    def fake_worker(payload, **kwargs):
        return {"ok": True, "stdout": "__REA_READY__", "exit_code": 0}

    def fake_start(payload, **kwargs):
        captured["timeout"] = payload.get("timeout_seconds")
        return {"ok": True, "task_id": "t-9"}

    with patch(MODULE + ".call_host_worker", side_effect=fake_worker), patch(
        MODULE + ".start_background_job", side_effect=fake_start
    ), patch(MODULE + "._resolve_vlm_env", return_value={}):
        json.loads(tool._run(video="/d/videos/ref.mp4", timeout_seconds=999999))
    # 4h 硬天花板留 60s 收尾余量
    assert captured["timeout"] == 4 * 3600 - 60
