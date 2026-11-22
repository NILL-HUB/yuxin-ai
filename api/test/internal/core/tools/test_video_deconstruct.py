"""video_deconstruct 参考视频拆解工具单测（mock 设备 worker）。

覆盖：URL/本机路径两种输入的脚本构造、缺 CLI 的安装指引、拆解失败详情、
成功返回 VIDEO.md 摘要、参数转义（防命令注入）。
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
    # shlex.quote 会把单引号转义成 '"'"'，注入片段只能是字面量
    assert "'\"'\"'" in script
    assert "a.mp4'; rm" not in script


def test_run_returns_install_hint_when_cli_missing():
    tool = VideoDeconstructTool(requester="acc-1")
    with patch(
        MODULE + ".call_host_worker",
        return_value={"ok": True, "stdout": "__REA_VIDEO_MISSING__", "exit_code": 3},
    ):
        data = json.loads(tool._run(video="https://example.com/a.mp4"))
    assert data["ok"] is False
    assert data["needs_install"] is True
    assert "pip install" in data["error"]


def test_run_returns_failure_detail():
    tool = VideoDeconstructTool(requester="acc-1")
    with patch(
        MODULE + ".call_host_worker",
        return_value={
            "ok": True,
            "stdout": "__REA_FAILED__\nffmpeg: not found",
            "exit_code": 4,
        },
    ):
        data = json.loads(tool._run(video="/d/videos/ref.mp4"))
    assert data["ok"] is False
    assert "ffmpeg: not found" in data["detail"]


def test_run_returns_video_md_on_success():
    tool = VideoDeconstructTool(requester="acc-1")
    with patch(
        MODULE + ".call_host_worker",
        return_value={"ok": True, "stdout": "# VIDEO.md\n1. 实拍 2. AI", "exit_code": 0},
    ):
        data = json.loads(tool._run(video="https://example.com/a.mp4", lang="zh"))
    assert data["ok"] is True
    assert data["out_dir"].startswith("$HOME/yujianwo-rea/")
    assert data["video_md"].startswith("# VIDEO.md")


def test_run_rejects_empty_video():
    tool = VideoDeconstructTool(requester="acc-1")
    data = json.loads(tool._run(video=""))
    assert data["ok"] is False
    assert "不能为空" in data["error"]
