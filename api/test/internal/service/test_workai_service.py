"""小狐狸（WorkAI）客户端纯逻辑单测（不触外网）。"""
import pytest

from internal.exception import FailException
from internal.service.workai_service import WorkAIService


class _Response:
    def __init__(self, body, status_code=200):
        self._body = body
        self.status_code = status_code

    def json(self):
        return self._body


class _Session:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def test_parse_srt_returns_render_ass_cues():
    content = (
        "\ufeff1\r\n"
        "00:00:00,000 --> 00:00:01,500\r\n"
        "第一句\r\n\r\n"
        "2\r\n"
        "00:00:01,500 --> 00:00:03,200\r\n"
        "<b>第二句</b>\r\n"
    )
    cues = WorkAIService.parse_srt(content)
    assert cues == [
        {"start": 0.0, "end": 1.5, "text": "第一句", "role": "subtitle"},
        {"start": 1.5, "end": 3.2, "text": "第二句", "role": "subtitle"},
    ]


def test_parse_srt_skips_invalid_blocks():
    assert WorkAIService.parse_srt("") == []
    assert WorkAIService.parse_srt("not a subtitle") == []


def test_auth_failure_is_readable(monkeypatch):
    service = WorkAIService()
    service._session = _Session(
        _Response({"errno": 1, "message": "Authentication failed"})
    )
    monkeypatch.setattr(WorkAIService, "resolve_api_key", staticmethod(lambda: "bad"))
    with pytest.raises(FailException) as excinfo:
        service.get_balance()
    assert "鉴权失败" in str(excinfo.value)


def test_submit_tts_returns_task_id(monkeypatch):
    service = WorkAIService()
    captured = {}

    def _fake_post(path, payload):
        captured["path"] = path
        captured["payload"] = payload
        return {"task_id": "tts-1"}

    monkeypatch.setattr(service, "_post", _fake_post)
    task_id = service.submit_tts("大家好", "yunxuan", speed=1.2)
    assert task_id == "tts-1"
    assert captured["path"] == "/api/v1/tts"
    assert captured["payload"]["voice_type"] == "public"
    assert captured["payload"]["voice_id"] == "yunxuan"
    assert captured["payload"]["speed"] == 1.2


def test_submit_tts_rejects_unknown_voice_and_long_text(monkeypatch):
    service = WorkAIService()
    monkeypatch.setattr(service, "_post", lambda path, payload: {"task_id": "x"})
    with pytest.raises(FailException):
        service.submit_tts("内容", "not-a-voice")
    with pytest.raises(FailException):
        service.submit_tts("字" * 2001, "yunxuan")


def test_wait_task_success_and_failure(monkeypatch):
    service = WorkAIService()
    monkeypatch.setattr(
        service, "get_task_detail", lambda kind, task: {"status": "1", "audio_url": "u"}
    )
    assert service.wait_task("tts", "t1", timeout=5)["audio_url"] == "u"

    monkeypatch.setattr(
        service,
        "get_task_detail",
        lambda kind, task: {"status": 2, "fail_reason": "素材不可用"},
    )
    with pytest.raises(FailException) as excinfo:
        service.wait_task("lipsync", "t2", timeout=5)
    assert "素材不可用" in str(excinfo.value)
