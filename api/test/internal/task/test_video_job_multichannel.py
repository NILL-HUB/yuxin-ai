"""轮询器的**多通道**分派（2026-12-02）。

## 为什么必须测

接入方舟/SiliconFlow 后，`ai_video_job` 里会同时存在三种 `provider`：

| provider | 查询 | 下载 |
|---|---|---|
| `bailian` | `BailianVideoService.query_task`（CLI） | `service.download_task` |
| `ark` | `video_job_channel.query_http_video_job` | HTTP GET |
| `siliconflow` | 同上 | 同上 |

分派写错的后果是**静默且严重**：拿方舟的 task_id 去调百炼 CLI，百炼会返回
「任务不存在」，轮询器据此把作业标成 failed —— 用户看到「生成失败」，而供应商
其实正在正常出片（并且已经计费）。

本文件只测分派层（`_query_job` / `_download_job`）与提交任务的任务体，
不跑真实网络、不产生费用。
"""
from types import SimpleNamespace

import pytest

from internal.model import AiVideoJob
from internal.task import bailian_video_tasks as tasks


class _FakeSelf:
    max_retries = 0


def _invoke(task, self_obj, *args, **kwargs):
    raw = getattr(task.run, "__func__", task.run)
    return raw(self_obj, *args, **kwargs)


class _Session:
    def __init__(self, *, jobs=None):
        self.added: list = []
        self.commits = 0
        self.rollbacks = 0
        self._jobs = list(jobs or [])

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def query(self, model):
        outer = self

        class _Q:
            wanted_id = None

            def filter(self, *args, **kwargs):
                for arg in args:
                    left = getattr(arg, "left", None)
                    if getattr(left, "key", None) != "id":
                        continue
                    value = getattr(getattr(arg, "right", None), "value", None)
                    if value is not None:
                        self.wanted_id = value
                return self

            def order_by(self, *args, **kwargs):
                return self

            def one_or_none(self):
                if self.wanted_id is not None:
                    for item in outer._jobs:
                        if str(item.id) == str(self.wanted_id):
                            return item
                    return None
                return outer._jobs[0] if outer._jobs else None

        return _Q()


class TestJobChannelDispatch:
    def test_ark_job_goes_to_http_channel(self, monkeypatch):
        """ark 作业必须走 HTTP 通道，不能调百炼 CLI（会误判「任务不存在」）。"""
        calls = {}

        from internal.service import video_job_channel as channel

        def _query(**kwargs):
            calls.update(kwargs)
            return {"status": "running", "video_url": ""}

        monkeypatch.setattr(channel, "query_http_video_job", _query)

        job = SimpleNamespace(provider="ark", model="doubao-seedance-2-5-260628", task_id="cgt-1")
        service = SimpleNamespace(query_task=lambda tid: pytest.fail("不该调用百炼 CLI"))

        out = tasks._query_job(service=service, job=job)
        assert out["status"] == "running"
        assert calls == {
            "provider": "ark",
            "model": "doubao-seedance-2-5-260628",
            "task_id": "cgt-1",
        }

    def test_siliconflow_job_goes_to_http_channel(self, monkeypatch):
        from internal.service import video_job_channel as channel

        monkeypatch.setattr(
            channel, "query_http_video_job",
            lambda **kw: {"status": "succeeded", "video_url": "https://v/1.mp4"},
        )
        job = SimpleNamespace(provider="siliconflow", model="Wan2.2", task_id="req-1")
        service = SimpleNamespace(query_task=lambda tid: pytest.fail("不该调用百炼 CLI"))

        out = tasks._query_job(service=service, job=job)
        assert out["video_url"] == "https://v/1.mp4"

    def test_bailian_job_still_uses_cli(self, monkeypatch):
        """百炼作业保持原路径（不改写为 HTTP，那是「为统一而统一」）。"""
        from internal.service import video_job_channel as channel

        monkeypatch.setattr(
            channel, "query_http_video_job",
            lambda **kw: pytest.fail("百炼不该走 HTTP 通道"),
        )
        job = SimpleNamespace(provider="bailian", model="wan2.7-t2v", task_id="bl-1")
        service = SimpleNamespace(query_task=lambda tid: {"status": "running", "video_url": ""})

        out = tasks._query_job(service=service, job=job)
        assert out["status"] == "running"

    def test_unknown_provider_falls_back_to_cli(self):
        """历史数据可能没有 provider（默认 'bailian'），不能因此崩溃。"""
        job = SimpleNamespace(provider="", model="", task_id="t")
        service = SimpleNamespace(query_task=lambda tid: {"status": "running"})
        assert tasks._query_job(service=service, job=job)["status"] == "running"


class TestDownloadDispatch:
    def test_ark_downloads_from_url(self, monkeypatch, tmp_path):
        from internal.service import video_job_channel as channel

        captured = {}
        monkeypatch.setattr(
            channel, "download_video_url",
            lambda url, dest: captured.update({"url": url, "dest": dest}),
        )
        job = SimpleNamespace(provider="ark", task_id="cgt-1")
        service = SimpleNamespace(download_task=lambda tid, dest: pytest.fail("不该用百炼下载"))

        dest = tmp_path / "out.mp4"
        tasks._download_job(
            service=service, job=job,
            result={"status": "succeeded", "video_url": "https://v/1.mp4"},
            dest=dest,
        )
        assert captured == {"url": "https://v/1.mp4", "dest": dest}

    def test_ark_success_without_url_raises(self, tmp_path):
        """成功但无地址：必须报错让上层走重试预算，而不是写一个空文件入库。"""
        job = SimpleNamespace(provider="ark", task_id="cgt-1")
        service = SimpleNamespace(download_task=lambda tid, dest: None)
        with pytest.raises(RuntimeError) as exc:
            tasks._download_job(
                service=service, job=job,
                result={"status": "succeeded", "video_url": ""},
                dest=tmp_path / "out.mp4",
            )
        assert "视频地址" in str(exc.value)

    def test_bailian_download_uses_cli(self, monkeypatch, tmp_path):
        from internal.service import video_job_channel as channel

        monkeypatch.setattr(
            channel, "download_video_url",
            lambda url, dest: pytest.fail("百炼不该走 HTTP 下载"),
        )
        called = {}
        job = SimpleNamespace(provider="bailian", task_id="bl-1")
        service = SimpleNamespace(
            download_task=lambda tid, dest: called.update({"tid": tid, "dest": dest})
        )
        dest = tmp_path / "out.mp4"
        tasks._download_job(
            service=service, job=job, result={"status": "succeeded"}, dest=dest
        )
        assert called == {"tid": "bl-1", "dest": dest}


class TestSubmitVideoJobTask:
    def _install(self, monkeypatch, *, session, service):
        monkeypatch.setattr(tasks, "_load_service", lambda: service)
        monkeypatch.setattr(tasks, "_load_db", lambda: SimpleNamespace(session=session))
        monkeypatch.setattr(
            tasks, "_load_account", lambda account_id: SimpleNamespace(id=account_id)
        )

    def test_rejects_unknown_channel(self):
        with pytest.raises(ValueError) as exc:
            _invoke(
                tasks.submit_video_job_task, _FakeSelf(),
                "nonexistent", "m", "p",
            )
        assert "nonexistent" in str(exc.value)

    def test_ark_channel_dispatches_to_http_submitter(self, monkeypatch):
        session = _Session()
        service = SimpleNamespace(submit_task=lambda **kw: pytest.fail("ark 不该走百炼 CLI"))
        self._install(monkeypatch, session=session, service=service)

        from internal.service import video_job_channel as channel

        captured = {}

        def _submit(**kwargs):
            captured.update(kwargs)
            return {"task_id": "cgt-1", "model": kwargs["model"], "provider": "ark"}

        monkeypatch.setattr(channel, "submit_http_video_task", _submit)

        out = _invoke(
            tasks.submit_video_job_task, _FakeSelf(),
            "ark", "doubao-seedance-2-5-260628", "猫打哈欠",
            ["https://a/1.png"], 5, "720p", "16:9", {"generate_audio": True},
            "acc-1", "名字", "m-1", "c-1",
        )

        assert out["task_id"] == "cgt-1"
        assert captured["provider"] == "ark"
        assert captured["image_urls"] == ["https://a/1.png"]
        assert captured["extra"] == {"generate_audio": True}
        job = session.added[0]
        assert job.provider == "ark"
        assert job.task_id == "cgt-1"
        assert job.message_id == "m-1"

    def test_bailian_channel_uses_cli_submitter(self, monkeypatch):
        session = _Session()
        captured = {}

        def _submit(**kwargs):
            captured.update(kwargs)
            return {"task_id": "bl-1", "model": kwargs["model"]}

        service = SimpleNamespace(submit_task=_submit)
        self._install(monkeypatch, session=session, service=service)

        out = _invoke(
            tasks.submit_video_job_task, _FakeSelf(),
            "bailian", "wan2.7-t2v", "麦田", ["https://a/1.png"], 3, "720P", "16:9", None,
            "acc-1", "名", "m-1", "c-1",
        )
        assert out["task_id"] == "bl-1"
        # 百炼 CLI 只接受单个首帧
        assert captured["image_url"] == "https://a/1.png"
        assert session.added[0].provider == "bailian"

    def test_submit_failure_marks_job_failed_and_notifies(self, monkeypatch):
        session = _Session()
        service = SimpleNamespace(submit_task=lambda **kw: (_ for _ in ()).throw(RuntimeError("额度不足")))
        self._install(monkeypatch, session=session, service=service)

        notified = {}
        monkeypatch.setattr(
            tasks, "_notify_failed",
            lambda **kw: notified.update(kw),
        )

        with pytest.raises(RuntimeError):
            _invoke(
                tasks.submit_video_job_task, _FakeSelf(),
                "bailian", "m", "p", [], 0, "", "", None, "acc-1", "名", "m-1", "c-1",
            )

        job = session.added[0]
        assert job.status == AiVideoJob.STATUS_FAILED
        assert "额度不足" in job.error
        assert "额度不足" in notified["error_message"]
