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
    assert '.rea_env' in script
    # key 不进命令行明文：脚本里不应出现原始 key
    assert "sk-secret-123" not in script


def test_run_uses_vlm_env_when_available():
    tool = VideoDeconstructTool(requester="acc-1")
    captured = {}

    def fake_worker(payload, **kwargs):
        captured["command"] = payload.get("command") or ""
        return {"ok": True, "stdout": "# VIDEO.md", "exit_code": 0}

    with patch(
        MODULE + ".call_host_worker", side_effect=fake_worker
    ), patch(
        MODULE + "._resolve_vlm_env",
        return_value={"REA_VLM_BASE_URL": "u", "REA_VLM_API_KEY": "k", "REA_VLM_MODEL": "m"},
    ):
        data = json.loads(tool._run(video="/d/videos/ref.mp4", use_vlm=True))
    assert data["ok"] is True
    assert "--vlm" in captured["command"]


def test_run_skips_vlm_by_default():
    """默认关 VLM：当前 vision_analyze 模型慢，多镜头会超设备端 300s 上限。"""
    tool = VideoDeconstructTool(requester="acc-1")
    captured = {}

    def fake_worker(payload, **kwargs):
        captured["command"] = payload.get("command") or ""
        return {"ok": True, "stdout": "# VIDEO.md", "exit_code": 0}

    with patch(MODULE + ".call_host_worker", side_effect=fake_worker), patch(
        MODULE + "._resolve_vlm_env"
    ) as resolver:
        data = json.loads(tool._run(video="/d/videos/ref.mp4"))
    assert data["ok"] is True
    assert "--vlm" not in captured["command"]
    resolver.assert_not_called()


def test_build_command_defaults_to_no_packaging():
    """包装层（逐句字幕 OCR）默认关闭：长视频会因此多花约 100 秒并超时。"""
    script, _ = _build_command(
        video="/d/videos/ref.mp4", run_dir="$HOME/x", lang="zh"
    )
    assert "--no-packaging" in script
    assert "timeout 280" in script


def test_build_command_can_enable_packaging():
    script, _ = _build_command(
        video="/d/videos/ref.mp4", run_dir="$HOME/x", lang="zh", packaging=True
    )
    assert "--no-packaging" not in script


def test_run_timeout_returns_actionable_hint():
    tool = VideoDeconstructTool(requester="acc-1")
    with patch(
        MODULE + ".call_host_worker",
        return_value={
            "ok": True,
            "stdout": "__REA_FAILED__\nVLM attempt 1 failed: read timed out\n__REA_TIMEOUT__",
            "exit_code": 4,
        },
    ):
        data = json.loads(tool._run(video="/d/videos/ref.mp4", use_vlm=True))
    assert data["ok"] is False
    assert "超时" in data["error"]
    assert "use_vlm=false" in data["hint"]
    # 内部标记不应回显给模型
    assert "__REA_TIMEOUT__" not in data["detail"]
