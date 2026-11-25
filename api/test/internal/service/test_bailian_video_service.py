"""百炼视频生成服务单测：异步三段式（提交 / 查状态 / 下载）与入库。

隔离真实 `bl` 调用与成品库写入：子进程执行与 injector 均以替身注入，
只验证服务自身的契约（命令拼装、env 注入、状态归一、入库调用与返回结构）。

背景（2026-10-13）：同步 `generate_video`（`--download` 一路等到底）已删除——
它会把一个 Celery worker 绑住最长 55 分钟。现在是「提交（秒级）→ 查状态（秒级）→
下载（仅成功后一次）」，长等待由 beat 轮询承担。
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from internal.service.bailian_video_service import BailianVideoError, BailianVideoService


class _FakeProc:
    def __init__(self, *, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def test_submit_task_rejects_empty_prompt():
    service = BailianVideoService()
    with pytest.raises(BailianVideoError):
        service.submit_task(prompt="   ")


def test_submit_task_requires_credential(monkeypatch):
    service = BailianVideoService()
    monkeypatch.setattr(service, "_resolve_api_key", lambda: "")
    with pytest.raises(BailianVideoError) as exc:
        service.submit_task(prompt="太阳升起")
    assert "DASHSCOPE_API_KEY" in str(exc.value)


def test_submit_task_builds_async_cli_command(monkeypatch):
    """提交必须是 `--async`（只拿 task_id，不等出片）——这是「不绑线程」的关键。"""
    service = BailianVideoService()
    calls: dict = {}

    def _fake_run(cmd, **kwargs):
        calls["cmd"] = cmd
        calls["env"] = kwargs.get("env") or {}
        return _FakeProc(stdout='{"task_id": "task-abc"}')

    monkeypatch.setattr("internal.lib.process_runner.run_command", _fake_run)
    monkeypatch.setattr(service, "_resolve_api_key", lambda: "sk-test")

    result = service.submit_task(
        prompt="夕阳下的麦田", model="wan2.7-t2v", duration=3,
        resolution="720p", ratio="16:9", image_url="https://img/x.png",
    )

    cmd = calls["cmd"]
    assert cmd[:3] == ["bl", "video", "generate"]
    assert "--async" in cmd, "提交阶段必须异步（不得等待出片）"
    assert "--download" not in cmd, "提交阶段不应下载产物"
    assert cmd[cmd.index("--prompt") + 1] == "夕阳下的麦田"
    assert cmd[cmd.index("--model") + 1] == "wan2.7-t2v"
    assert cmd[cmd.index("--duration") + 1] == "3"
    assert cmd[cmd.index("--resolution") + 1] == "720P"  # 归一为大写
    assert cmd[cmd.index("--image") + 1] == "https://img/x.png"
    # 凭证经 env 注入子进程（bl 读 DASHSCOPE_API_KEY）
    assert calls["env"]["DASHSCOPE_API_KEY"] == "sk-test"
    assert result == {"task_id": "task-abc", "model": "wan2.7-t2v"}


def test_submit_task_raises_readable_error_without_task_id(monkeypatch):
    service = BailianVideoService()
    monkeypatch.setattr(service, "_resolve_api_key", lambda: "sk-test")
    monkeypatch.setattr(
        "internal.lib.process_runner.run_command",
        lambda cmd, **kwargs: _FakeProc(stdout="", stderr="boom: model unavailable", returncode=1),
    )

    with pytest.raises(BailianVideoError) as exc:
        service.submit_task(prompt="测试")

    assert "提交失败" in str(exc.value)
    assert "model unavailable" in str(exc.value)


def test_submit_task_reports_cli_missing(monkeypatch):
    service = BailianVideoService()
    monkeypatch.setattr(service, "_resolve_api_key", lambda: "sk-test")

    def _boom(cmd, **kwargs):
        raise FileNotFoundError("bl")

    monkeypatch.setattr("internal.lib.process_runner.run_command", _boom)
    with pytest.raises(BailianVideoError, match="bailian-cli"):
        service.submit_task(prompt="测试")


def test_query_task_normalizes_status_and_extracts_url(monkeypatch):
    service = BailianVideoService()
    monkeypatch.setattr(service, "_resolve_api_key", lambda: "sk-test")
    calls: dict = {}

    def _fake_run(cmd, **kwargs):
        calls["cmd"] = cmd
        return _FakeProc(
            stdout='{"task_status": "SUCCEEDED", "video_url": "https://cdn/v.mp4", "message": ""}'
        )

    monkeypatch.setattr("internal.lib.process_runner.run_command", _fake_run)

    result = service.query_task("task-abc")

    assert calls["cmd"][:4] == ["bl", "video", "task", "get"]
    assert calls["cmd"][calls["cmd"].index("--task-id") + 1] == "task-abc"
    assert result["status"] == "succeeded"
    assert result["video_url"] == "https://cdn/v.mp4"


def test_normalize_status_maps_all_known_values():
    normalize = BailianVideoService._normalize_status
    assert normalize({"task_status": "PENDING"}) == "pending"
    assert normalize({"task_status": "RUNNING"}) == "running"
    assert normalize({"task_status": "SUCCEEDED"}) == "succeeded"
    assert normalize({"task_status": "FAILED"}) == "failed"
    assert normalize({"status": "CANCELED"}) == "failed"
    # 未知一律 unknown：调用方按「未完成」处理，绝不误判成功
    assert normalize({}) == "unknown"
    assert normalize({"task_status": "WHAT"}) == "unknown"


def test_query_task_requires_task_id():
    service = BailianVideoService()
    with pytest.raises(BailianVideoError, match="任务 id"):
        service.query_task("")


def test_download_task_rejects_empty_output(monkeypatch, tmp_path):
    service = BailianVideoService()
    monkeypatch.setattr(service, "_resolve_api_key", lambda: "sk-test")

    def _fake_run(cmd, **kwargs):
        # 退出码 0 但没有产物（bl 可能如此）——必须判失败，不能当成功
        return _FakeProc(returncode=0)

    monkeypatch.setattr("internal.lib.process_runner.run_command", _fake_run)

    with pytest.raises(BailianVideoError, match="下载失败"):
        service.download_task("task-abc", tmp_path / "out.mp4")


def test_download_task_returns_path_when_output_present(monkeypatch, tmp_path):
    service = BailianVideoService()
    monkeypatch.setattr(service, "_resolve_api_key", lambda: "sk-test")
    calls: dict = {}

    def _fake_run(cmd, **kwargs):
        calls["cmd"] = cmd
        idx = cmd.index("--out")  # 实测：下载用 --out（--output 是全局格式开关）
        Path(cmd[idx + 1]).write_bytes(b"x" * 4096)
        return _FakeProc(returncode=0)

    monkeypatch.setattr("internal.lib.process_runner.run_command", _fake_run)

    out = service.download_task("task-abc", tmp_path / "out.mp4")
    assert out.is_file()
    assert "--out" in calls["cmd"]
    assert calls["cmd"][:4] == ["bl", "video", "download", "--task-id"]


def test_store_video_stores_and_returns_artifact(monkeypatch, tmp_path):
    service = BailianVideoService()
    stored: dict = {}

    class _FakeKB:
        def store_render_output(self, *, account, video_path, name):
            stored["name"] = name
            stored["path"] = str(video_path)
            return SimpleNamespace(id="doc-1", knowledge_base_id="kb-1", name=name)

        def build_output_artifact(self, document):
            return {"url": "/storage/fake.mp4"}

    import app.http.module as module

    monkeypatch.setattr(module.injector, "get", lambda cls: _FakeKB())

    target = tmp_path / "output.mp4"
    target.write_bytes(b"x" * 4096)
    result = service.store_video(account=object(), video_path=target, name="测试成片")

    assert stored["name"] == "测试成片"
    assert result["document_id"] == "doc-1"
    assert result["artifact"] == {"url": "/storage/fake.mp4"}


# ── JSON 提取（2026-10-13 实测缺陷回归） ────────────────────────────────────
#
# 真实 `bl video task get --output json` 返回**多行** JSON；成功结果还含嵌套对象。
# 旧实现用 r"\{.*?\}"（且漏 DOTALL）→ 跨行匹配不上 / 内层 } 提前截断 → 状态永远判成
# unknown → **永不下载**（最隐蔽的一类失效）。故用括号深度扫描并锁定这两个用例。


def test_extract_json_handles_multiline_output():
    text = '{\n  "task_id": "task-x",\n  "task_status": "UNKNOWN",\n  "request_id": "r-1"\n}\n'
    payload = BailianVideoService._extract_json(text)
    assert payload["task_id"] == "task-x"
    assert BailianVideoService._normalize_status(payload) == "failed"


def test_extract_json_handles_nested_objects_and_leading_logs():
    text = (
        "some log line\n"
        '{"task_id": "task-y", "task_status": "SUCCEEDED", '
        '"output": {"video_url": "https://cdn/v.mp4", "nested": {"a": 1}}}\n'
    )
    payload = BailianVideoService._extract_json(text)
    assert payload["task_status"] == "SUCCEEDED"
    assert BailianVideoService._extract_video_url(payload) == "https://cdn/v.mp4"
    assert BailianVideoService._extract_video_url(payload["output"]) == "https://cdn/v.mp4"


def test_extract_json_returns_empty_when_no_object():
    assert BailianVideoService._extract_json("no json here") == {}
    assert BailianVideoService._extract_json("") == {}


def test_extract_message_turns_bare_status_into_readable_text():
    """裸状态码必须转中文说明——否则用户只会看到 "UNKNOWN"。"""
    message = BailianVideoService._extract_message({"task_status": "UNKNOWN"})
    assert "UNKNOWN" not in message
    assert "百炼侧" in message
    # 有明确原因时优先透传
    assert BailianVideoService._extract_message({"message": "内容不合规"}) == "内容不合规"
