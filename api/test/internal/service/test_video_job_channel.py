"""视频作业通道（`internal/service/video_job_channel.py`）——2026-12-02。

## 锁住什么

1. **HTTP 通道判定**：只有 ark / siliconflow 走 HTTP；bailian 仍走 CLI，
   不能因为接入新供应商把百炼改成 HTTP（那是「为统一而统一」）。
2. **提交结果解析**：拿不到 task_id 必须报错，不能返回空让作业卡在「已提交但无 id」。
3. **凭证缺失的可操作报错**：模型被停用时提示「已在模型池停用」，
   而不是一句「查询失败」。
4. **下载体积校验**：小于 1KB 判空壳产物（与剪辑链路同一判定口径）。

所有网络调用都被替身接管，**不发真实请求、不产生费用**。
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from internal.service import video_job_channel as channel


class _FakeResponse:
    def __init__(self, *, status_code=200, payload=None, text="", chunks=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self._chunks = chunks or []

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def iter_content(self, chunk_size=1):
        for chunk in self._chunks:
            yield chunk

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestChannelRouting:
    def test_http_channels(self):
        assert channel.is_http_channel("ark") is True
        assert channel.is_http_channel("siliconflow") is True

    def test_bailian_stays_cli(self):
        """百炼不在 HTTP 通道集合里——它已有 CLI 封装，不该被改写成 HTTP。"""
        assert channel.is_http_channel("bailian") is False
        assert channel.is_http_channel("") is False


class TestResolveCredentials:
    def test_finds_by_model_name(self, monkeypatch):
        from internal.service import language_model_service as lms

        monkeypatch.setattr(
            lms.LanguageModelService,
            "list_provider_credentials",
            classmethod(lambda cls, model_type, **kw: [
                {"model": "other", "base_url": "https://x", "api_key": "k1"},
                {"model": "want-me", "base_url": "https://ark/x", "api_key": "k2"},
            ]),
        )
        assert channel._resolve_credentials("want-me") == ("https://ark/x", "k2")

    def test_missing_model_reports_disabled(self, monkeypatch):
        """模型被停用/删除时要给出可操作提示，而不是「查询失败」。"""
        from internal.service import language_model_service as lms

        monkeypatch.setattr(
            lms.LanguageModelService,
            "list_provider_credentials",
            classmethod(lambda cls, model_type, **kw: []),
        )
        with pytest.raises(channel.VideoJobChannelError) as exc:
            channel._resolve_credentials("gone-model")
        assert "gone-model" in str(exc.value)
        assert "停用" in str(exc.value)

    def test_empty_model_raises(self):
        with pytest.raises(channel.VideoJobChannelError):
            channel._resolve_credentials("")


class TestSubmitHttpVideoTask:
    def test_rejects_non_http_channel(self):
        with pytest.raises(channel.VideoJobChannelError) as exc:
            channel.submit_http_video_task(provider="bailian", model="m", prompt="p")
        assert "bailian" in str(exc.value)

    def test_submits_and_returns_task_id(self, monkeypatch):
        monkeypatch.setattr(channel, "_resolve_credentials", lambda m: ("https://ark/x", "key"))
        captured = {}

        def _post(url, **kwargs):
            captured["url"] = url
            captured["json"] = kwargs.get("json")
            return _FakeResponse(payload={"id": "cgt-abc"})

        monkeypatch.setattr(channel.requests, "post", _post)

        out = channel.submit_http_video_task(
            provider="ark",
            model="doubao-seedance-2-5-260628",
            prompt="猫",
            duration=5,
            resolution="720p",
        )
        assert out == {
            "task_id": "cgt-abc",
            "model": "doubao-seedance-2-5-260628",
            "provider": "ark",
        }
        assert captured["url"] == "https://ark/x/contents/generations/tasks"
        assert captured["json"]["content"] == [{"type": "text", "text": "猫"}]

    def test_missing_task_id_is_error(self, monkeypatch):
        """响应里没有任务 id 必须报错——否则作业会卡在「已提交但无 id」。"""
        monkeypatch.setattr(channel, "_resolve_credentials", lambda m: ("https://ark/x", "key"))
        monkeypatch.setattr(
            channel.requests, "post",
            lambda url, **kw: _FakeResponse(payload={"status": "queued"}),
        )
        with pytest.raises(channel.VideoJobChannelError) as exc:
            channel.submit_http_video_task(provider="ark", model="m", prompt="p")
        assert "任务 id" in str(exc.value)

    def test_http_error_surfaces_provider_message(self, monkeypatch):
        """供应商的 ModelNotOpen 这类原因必须透出（用户才知道要开通）。"""
        monkeypatch.setattr(channel, "_resolve_credentials", lambda m: ("https://ark/x", "key"))
        monkeypatch.setattr(
            channel.requests, "post",
            lambda url, **kw: _FakeResponse(
                status_code=404,
                payload={"error": {"code": "ModelNotOpen", "message": "账号未开通该模型"}},
            ),
        )
        with pytest.raises(channel.VideoJobChannelError) as exc:
            channel.submit_http_video_task(provider="ark", model="m", prompt="p")
        assert "404" in str(exc.value)
        assert "未开通" in str(exc.value)


class TestQueryHttpVideoJob:
    def test_ark_uses_get_on_task_path(self, monkeypatch):
        monkeypatch.setattr(channel, "_resolve_credentials", lambda m: ("https://ark/x", "key"))
        captured = {}

        def _get(url, **kwargs):
            captured["url"] = url
            return _FakeResponse(
                payload={"status": "succeeded", "content": {"video_url": "https://v/1.mp4"}}
            )

        monkeypatch.setattr(channel.requests, "get", _get)

        out = channel.query_http_video_job(provider="ark", model="m", task_id="cgt-1")
        assert captured["url"] == "https://ark/x/contents/generations/tasks/cgt-1"
        assert out["status"] == "succeeded"
        assert out["video_url"] == "https://v/1.mp4"

    def test_siliconflow_uses_post_with_task_id(self, monkeypatch):
        monkeypatch.setattr(channel, "_resolve_credentials", lambda m: ("https://sf/x", "key"))
        captured = {}

        def _post(url, **kwargs):
            captured["url"] = url
            captured["json"] = kwargs.get("json")
            return _FakeResponse(payload={"data": {"status": "Generating"}})

        monkeypatch.setattr(channel.requests, "post", _post)

        out = channel.query_http_video_job(provider="siliconflow", model="m", task_id="req-1")
        assert captured["url"] == "https://sf/x/video/status"
        assert captured["json"] == {"task_id": "req-1"}
        assert out["status"] == "running"

    def test_failed_status_carries_message(self, monkeypatch):
        monkeypatch.setattr(channel, "_resolve_credentials", lambda m: ("https://ark/x", "key"))
        monkeypatch.setattr(
            channel.requests, "get",
            lambda url, **kw: _FakeResponse(
                payload={"status": "failed", "error": {"message": "内容审核未通过"}}
            ),
        )
        out = channel.query_http_video_job(provider="ark", model="m", task_id="t")
        assert out["status"] == "failed"
        assert "审核" in out["message"]

    def test_success_but_no_url_yields_empty_video_url(self, monkeypatch):
        """成功但没给地址：交给上层判失败，不能在这里抛（上层有重试预算）。"""
        monkeypatch.setattr(channel, "_resolve_credentials", lambda m: ("https://ark/x", "key"))
        monkeypatch.setattr(
            channel.requests, "get",
            lambda url, **kw: _FakeResponse(payload={"status": "succeeded"}),
        )
        out = channel.query_http_video_job(provider="ark", model="m", task_id="t")
        assert out["status"] == "succeeded"
        assert out["video_url"] == ""


class TestDownloadVideoUrl:
    def test_writes_file(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            channel.requests, "get",
            lambda url, **kw: _FakeResponse(chunks=[b"x" * 2048]),
        )
        target = tmp_path / "out.mp4"
        channel.download_video_url("https://v/1.mp4", target)
        assert target.exists()
        assert target.stat().st_size == 2048

    def test_rejects_empty_artifact(self, monkeypatch, tmp_path):
        """小于 1KB 判空壳产物（与剪辑链路同一口径）。"""
        monkeypatch.setattr(
            channel.requests, "get",
            lambda url, **kw: _FakeResponse(chunks=[b"x" * 10]),
        )
        with pytest.raises(channel.VideoJobChannelError) as exc:
            channel.download_video_url("https://v/1.mp4", tmp_path / "out.mp4")
        assert "过小" in str(exc.value)

    def test_missing_url_raises(self, tmp_path):
        with pytest.raises(channel.VideoJobChannelError):
            channel.download_video_url("", tmp_path / "out.mp4")
