"""视频编辑 Celery 任务：薄委托 + 重试语义。"""
import pytest

from internal.service.video_edit_service import VideoEditError
from internal.task import video_edit_tasks


class _FakeSelf:
    """模拟 Celery 的 bind=True self。"""

    def __init__(self):
        self.retries = []

    def retry(self, exc=None, **kwargs):
        self.retries.append(exc)
        raise RuntimeError(f"retry:{exc}")


def _invoke(task, self_obj, *args):
    """以显式 self 调用 Celery 任务体。

    模块级任务对象是 Celery Proxy（`bind=True`）：直调会由 Celery 自动把真实
    task 实例注入为 self，导致后续参数整体左移。故这里取底层函数，显式传入
    替身 self，才能验证重试语义。
    """
    raw = getattr(task.run, "__func__", task.run)
    return raw(self_obj, *args)


def _install_service(monkeypatch, *, result=None, error=None):
    calls = {}

    class _Svc:
        def trim_document(self, **kw):
            calls.update(kw)
            if error is not None:
                raise error
            return result or {"document_id": "d1"}

        def concat_documents(self, **kw):
            calls.update(kw)
            if error is not None:
                raise error
            return result or {"document_id": "d1"}

        def build_subtitle_payload(self, **kw):
            calls.update(kw)
            if error is not None:
                raise error
            return {
                "source": "https://cdn/x.mp4",
                "srt": "1" + chr(10),
                "name": kw.get("name") or "n",
            }

        def store_local_artifact(self, **kw):
            calls["stored_name"] = kw.get("name")
            return {"document_id": "d1"}

        def reassemble_document(self, **kw):
            calls.update(kw)
            if error is not None:
                raise error
            return result or {"document_id": "d1"}

    monkeypatch.setattr(video_edit_tasks, "_load_service", lambda: _Svc())
    # 账号加载依赖真实 DB 与 UUID 入参，测试替身直接回传，聚焦委托与重试语义
    monkeypatch.setattr(video_edit_tasks, "_load_account", lambda account_id: account_id)
    return calls


def test_trim_task_delegates_with_all_args(monkeypatch):
    calls = _install_service(monkeypatch)
    out = _invoke(
        video_edit_tasks.video_trim_task, _FakeSelf(),
        "kb-1", "doc-1", 1.0, 3.0, "成品", "acc-1",
    )
    assert out == {"document_id": "d1"}
    assert calls["knowledge_base_id"] == "kb-1"
    assert calls["document_id"] == "doc-1"
    assert calls["start_sec"] == 1.0
    assert calls["end_sec"] == 3.0
    assert calls["name"] == "成品"


def test_trim_task_retries_on_transient_error(monkeypatch):
    _install_service(monkeypatch, error=RuntimeError("io boom"))
    self_obj = _FakeSelf()
    with pytest.raises(RuntimeError, match="retry:"):
        _invoke(video_edit_tasks.video_trim_task, self_obj, "kb", "doc", 0.0, 1.0, "n", "acc")
    assert len(self_obj.retries) == 1


def test_trim_task_does_not_retry_business_error(monkeypatch):
    # VideoEditError 是业务失败（参数非法/素材不存在），重试无意义
    _install_service(monkeypatch, error=VideoEditError("结束时间超出视频时长"))
    self_obj = _FakeSelf()
    with pytest.raises(VideoEditError, match="超出视频时长"):
        _invoke(video_edit_tasks.video_trim_task, self_obj, "kb", "doc", 0.0, 99.0, "n", "acc")
    assert self_obj.retries == []


def test_trim_task_forwards_segment_index(monkeypatch):
    """segment_index > 0 时透传给 service（按时间线段落选段）。"""
    calls = _install_service(monkeypatch)
    _invoke(
        video_edit_tasks.video_trim_task, _FakeSelf(),
        "kb-1", "doc-1", 0.0, None, "按段裁剪", "acc-1", False, "", "", 2,
    )
    assert calls["segment_index"] == 2


def test_trim_task_normalizes_zero_segment_index_to_none(monkeypatch):
    """segment_index=0 视作「未选段」，service 收到 None 走秒数路径。"""
    calls = _install_service(monkeypatch)
    _invoke(
        video_edit_tasks.video_trim_task, _FakeSelf(),
        "kb-1", "doc-1", 1.0, 3.0, "裁剪", "acc-1", False, "", "", 0,
    )
    assert calls["segment_index"] is None


def test_concat_task_passes_document_ids_through(monkeypatch):
    calls = _install_service(monkeypatch)
    _invoke(video_edit_tasks.video_concat_task, _FakeSelf(), "kb-1", ["d1", "d2"], "合片", "acc")
    assert calls["document_ids"] == ["d1", "d2"]


def test_subtitle_task_orchestrates_local_burn(monkeypatch):
    """字幕任务：服务端只构造负载，**烧录派到用户电脑**，取回后落库。

    2026-10-13 按「重任务只在用户设备执行」调整——烧录要重编码整条视频，
    且设备自带中文字体（服务端不再依赖镜像 fonts-noto-cjk）。
    """
    calls = _install_service(monkeypatch)
    cues = [{"start": 0.0, "end": 1.0, "text": "hi"}]

    from internal.core.tools.builtin_tools.providers.video_render_tools import (
        local_render_runner,
    )

    burned = {}

    def _fake_burn(*, subtitle_payload, account_id, name=""):
        burned["payload"] = subtitle_payload
        burned["account_id"] = account_id
        return {"ok": True, "path": "/tmp/out.mp4", "size_bytes": 10, "name": name}

    def _fake_fetch(*, account_id, artifact_path, cleanup=True):
        burned["fetched"] = artifact_path
        return {"ok": True, "name": "out.mp4", "content": b"bytes"}

    monkeypatch.setattr(local_render_runner, "burn_subtitles_on_local_device", _fake_burn)
    monkeypatch.setattr(local_render_runner, "fetch_local_artifact", _fake_fetch)

    out = _invoke(
        video_edit_tasks.video_subtitle_task, _FakeSelf(), "kb", "doc", cues, "n", "acc"
    )

    assert calls["cues"] == cues                      # 时间轴交给服务端解析
    assert burned["payload"]["source"] == "https://cdn/x.mp4"
    assert burned["fetched"] == "/tmp/out.mp4"        # 本机产物被取回
    assert calls["stored_name"] == "n"                # 取回后落库
    assert out == {"document_id": "d1"}


def test_subtitle_task_reports_readable_error_when_device_offline(monkeypatch):
    """桌面端离线：报可读原因（不静默失败、不退回服务端烧录）。"""
    _install_service(monkeypatch)

    from internal.core.tools.builtin_tools.providers.video_render_tools import (
        local_render_runner,
    )

    monkeypatch.setattr(
        local_render_runner,
        "burn_subtitles_on_local_device",
        lambda **_kw: {"ok": False, "unavailable": True, "error": "未找到可用的桌面设备"},
    )
    notified = []
    monkeypatch.setattr(
        video_edit_tasks, "notify_video_edit_failed",
        lambda **kw: notified.append(kw.get("error_message", "")),
    )

    import pytest

    from internal.service.video_edit_service import VideoEditError

    with pytest.raises(VideoEditError, match="桌面客户端"):
        _invoke(
            video_edit_tasks.video_subtitle_task, _FakeSelf(), "kb", "doc", None, "n", "acc"
        )
    assert any("桌面客户端" in m for m in notified)


def test_tasks_are_registered_in_celery_task_modules():
    """任务必须同时进 TASK_MODULES 与显式 import，否则 Celery 不认。"""
    from app.http.celery_app import TASK_MODULES

    assert "internal.task.video_edit_tasks" in TASK_MODULES


def test_task_names_are_stable():
    # 派发端按名字路由，改名即断链
    for task, expected in (
        (video_edit_tasks.video_trim_task, "internal.task.video_edit_tasks.video_trim_task"),
        (video_edit_tasks.video_concat_task, "internal.task.video_edit_tasks.video_concat_task"),
        (video_edit_tasks.video_subtitle_task, "internal.task.video_edit_tasks.video_subtitle_task"),
    ):
        assert task.name == expected


def test_reassemble_task_delegates_with_clips(monkeypatch):
    calls = _install_service(monkeypatch)
    clips = [{"document_id": "doc-1", "segment_index": 1}]
    out = _invoke(
        video_edit_tasks.video_reassemble_task, _FakeSelf(),
        "kb-1", "doc-1", clips, "新成片", "acc-1",
    )
    assert out == {"document_id": "d1"}
    assert calls["knowledge_base_id"] == "kb-1"
    assert calls["document_id"] == "doc-1"
    assert calls["clips"] == clips
    assert calls["name"] == "新成片"


def test_reassemble_task_does_not_retry_business_error(monkeypatch):
    _install_service(monkeypatch, error=VideoEditError("编排至少需要一个片段"))
    self_obj = _FakeSelf()
    with pytest.raises(VideoEditError, match="至少需要一个片段"):
        _invoke(video_edit_tasks.video_reassemble_task, self_obj, "kb", "doc", [], "n", "acc")
    assert self_obj.retries == []


def test_reassemble_task_retries_on_transient_error(monkeypatch):
    _install_service(monkeypatch, error=RuntimeError("io boom"))
    self_obj = _FakeSelf()
    with pytest.raises(RuntimeError, match="retry:"):
        _invoke(video_edit_tasks.video_reassemble_task, self_obj, "kb", "doc", [{"document_id": "d", "segment_index": 1}], "n", "acc")
    assert len(self_obj.retries) == 1


def test_reassemble_task_name_is_stable():
    # 派发端（工具/路由）按名字路由，改名即断链
    assert video_edit_tasks.video_reassemble_task.name == (
        "internal.task.video_edit_tasks.video_reassemble_task"
    )


# ── 草稿渲染任务（2026-10-16：渲染异步化的任务体） ───────────────────── #


def test_render_video_draft_task_delegates_to_execute_render(monkeypatch):
    """任务体薄委托：取 service + 执行；成功路径不回告失败。"""
    calls = {}

    class _DraftServiceStub:
        def execute_render(self, *, account, draft_id):
            calls["draft_id"] = draft_id
            calls["account"] = account
            return {"render": {"ok": True}, "draft": {"status": "rendered", "title": "t"}}

    monkeypatch.setattr(
        video_edit_tasks, "_load_draft_service", lambda: _DraftServiceStub()
    )

    notified = []
    monkeypatch.setattr(
        video_edit_tasks, "notify_video_edit_failed",
        lambda **kw: notified.append(kw),
    )
    monkeypatch.setattr(video_edit_tasks, "_load_account", lambda account_id: f"acc:{account_id}")

    out = _invoke(video_edit_tasks.render_video_draft_task, _FakeSelf(), "draft-1", "acc-1")
    assert out["render"]["ok"] is True
    assert calls["draft_id"] == "draft-1" and calls["account"] == "acc:acc-1"
    assert notified == []


def test_render_video_draft_task_reports_failure_readably(monkeypatch):
    """渲染失败（设备离线等）：经 notify_video_edit_failed 回告可读原因（用户在对话里也应收到）。"""
    class _DraftServiceStub:
        def execute_render(self, *, account, draft_id):
            return {
                "render": {"ok": False, "error": "未找到可用的桌面设备"},
                "draft": {"status": "failed", "title": "抄经短片"},
            }

    monkeypatch.setattr(video_edit_tasks, "_load_draft_service", lambda: _DraftServiceStub())
    notified = []
    monkeypatch.setattr(
        video_edit_tasks, "notify_video_edit_failed",
        lambda **kw: notified.append(kw),
    )
    monkeypatch.setattr(video_edit_tasks, "_load_account", lambda account_id: account_id)

    out = _invoke(video_edit_tasks.render_video_draft_task, _FakeSelf(), "draft-9", "acc-9")
    assert out["render"]["ok"] is False
    assert len(notified) == 1
    assert notified[0]["tool"] == "video_render_draft"
    assert "桌面设备" in notified[0]["error_message"]
    assert notified[0]["name"] == "抄经短片"


def test_render_video_draft_task_name_is_stable():
    from internal.task import video_edit_tasks as mod

    assert (
        mod.render_video_draft_task.name
        == "internal.task.video_edit_tasks.render_video_draft_task"
    )
