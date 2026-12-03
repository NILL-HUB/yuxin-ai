import base64
import json

from internal.core.tools.builtin_tools.providers.audio_tools.audio_tools import (
    AudioTranscribeTool,
    TtsSpeakTool,
    _fetch_audio_bytes,
)


class _FakeResponse:
    def iter_content(self, chunk_size):
        yield b"ID3"
        yield b"audio"


class _FakeAudioService:
    def __init__(self):
        self.tts_calls = []
        self.stt_calls = []

    def _create_tts_response(self, text, voice, language=""):
        self.tts_calls.append((text, voice, language))
        return _FakeResponse()

    def audio_to_text(self, storage, language="", provider="", model=""):
        self.stt_calls.append((language, provider, model))
        return "识别出来的文本"


def test_fetch_audio_bytes_from_data_uri():
    payload = base64.b64encode(b"abc").decode("ascii")
    assert _fetch_audio_bytes(f"data:audio/mpeg;base64,{payload}") == b"abc"


def test_tts_speak_returns_data_uri(monkeypatch):
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _FakeAudioService(),
    )
    result = json.loads(TtsSpeakTool()._run(text="你好", voice="alex"))
    assert result["ok"] is True
    assert result["audio_data_uri"].startswith("data:audio/mpeg;base64,")
    assert base64.b64decode(result["audio_data_uri"].split(",", 1)[1]) == b"ID3audio"


def test_tts_speak_passes_language(monkeypatch):
    service = _FakeAudioService()
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: service,
    )
    result = json.loads(TtsSpeakTool()._run(text="你好", voice="alex", language="zh"))
    assert result["ok"] is True
    assert service.tts_calls == [("你好", "alex", "zh")]


def test_tts_speak_rejects_empty_text(monkeypatch):
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _FakeAudioService(),
    )
    result = json.loads(TtsSpeakTool()._run(text="   "))
    assert result["ok"] is False


def test_audio_transcribe_returns_text(monkeypatch):
    service = _FakeAudioService()
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: service,
    )
    result = json.loads(AudioTranscribeTool()._run(audio_url="data:audio/wav;base64,AA=="))
    assert result["ok"] is True
    assert result["text"] == "识别出来的文本"
    assert service.stt_calls == [("", "", "")]


def test_audio_transcribe_passes_language_provider_model(monkeypatch):
    service = _FakeAudioService()
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: service,
    )
    result = json.loads(
        AudioTranscribeTool()._run(
            audio_url="data:audio/wav;base64,AA==",
            language="zh",
            provider="gpt_transcribe",
            model="custom/asr",
        )
    )
    assert result["ok"] is True
    assert service.stt_calls == [("zh", "gpt_transcribe", "custom/asr")]


def test_audio_transcribe_handles_failure(monkeypatch):
    class _BrokenService:
        def audio_to_text(self, storage, language="", provider="", model=""):
            raise RuntimeError("siliconflow down")

    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _BrokenService(),
    )
    result = json.loads(AudioTranscribeTool()._run(audio_url="data:audio/wav;base64,AA=="))
    assert result["ok"] is False
    assert "siliconflow down" in result["error"]


# ---------------------------------------------------------------------------
# 计费（2026-12-03 补：TTS/ASR 此前完全没有计费）
# ---------------------------------------------------------------------------

class _BillingAudioService(_FakeAudioService):
    @staticmethod
    def _resolve_tts_model():
        return "doubao-seed-audio-1-5-261128"

    @staticmethod
    def _resolve_asr_model(provider="", model="", configured_model=""):
        return "TeleAI/TeleSpeechASR"


def _capture_billing(monkeypatch):
    calls = []
    import internal.service.resource_billing_service as billing

    monkeypatch.setattr(
        billing,
        "charge_resource",
        lambda account_id, **kwargs: calls.append({"account_id": account_id, **kwargs}),
    )

    class _Row:
        id = "res-tts"
        provider = "VolcanoArk"

    class _Query:
        def filter(self, *_a, **_kw):
            return self

        def order_by(self, *_a, **_kw):
            return self

        def first(self):
            return _Row()

    class _Session:
        def query(self, *_a, **_kw):
            return _Query()

    class _DB:
        session = _Session()

    import internal.extension.database_extension as db_ext

    monkeypatch.setattr(db_ext, "db", _DB())
    return calls


def test_tts_speak_charges_on_success(monkeypatch):
    """TTS 成功出音频后必须按实际字符量计费（此前一次都没扣过）。"""
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _BillingAudioService(),
    )
    calls = _capture_billing(monkeypatch)

    tool = TtsSpeakTool(account_id="acc-1", message_id="msg-2")
    payload = json.loads(tool._run(text="你好世界", voice="alex"))

    assert payload["ok"] is True
    assert len(calls) == 1
    call = calls[0]
    assert call["account_id"] == "acc-1"
    assert call["quantity"] == 4          # 4 个字
    assert call["resource_kind"] == "tts"
    assert call["feature_key"] == "tts"
    assert call["task_id"] == "msg-2"


def test_tts_speak_no_charge_on_empty_text(monkeypatch):
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _BillingAudioService(),
    )
    calls = _capture_billing(monkeypatch)

    tool = TtsSpeakTool(account_id="acc-1")
    payload = json.loads(tool._run(text="   "))

    assert payload["ok"] is False
    assert calls == []


def test_tts_speak_no_charge_without_account(monkeypatch):
    """没有账号上下文（系统内部调用）不计费，也不报错。"""
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _BillingAudioService(),
    )
    calls = _capture_billing(monkeypatch)

    tool = TtsSpeakTool()
    payload = json.loads(tool._run(text="你好"))

    assert payload["ok"] is True
    assert calls == []


def test_audio_transcribe_charges_on_success(monkeypatch):
    """ASR 转写成功后按识别量计费（此前一次都没扣过）。"""
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _BillingAudioService(),
    )
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._fetch_audio_bytes",
        lambda _url: b"audio-bytes",
    )
    calls = _capture_billing(monkeypatch)

    tool = AudioTranscribeTool(account_id="acc-1", message_id="msg-3")
    payload = json.loads(tool._run(audio_url="https://x/a.wav"))

    assert payload["ok"] is True
    assert len(calls) == 1
    assert calls[0]["resource_kind"] == "asr"
    assert calls[0]["quantity"] == len("识别出来的文本")


def test_audio_transcribe_no_charge_on_failure(monkeypatch):
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._fetch_audio_bytes",
        lambda _url: (_ for _ in ()).throw(RuntimeError("download failed")),
    )
    calls = _capture_billing(monkeypatch)

    tool = AudioTranscribeTool(account_id="acc-1")
    payload = json.loads(tool._run(audio_url="https://x/a.wav"))

    assert payload["ok"] is False
    assert calls == []


def test_audio_billing_failure_does_not_break_result(monkeypatch):
    """扣费异常不能影响已生成的音频/文本（与图片同一约定）。"""
    import internal.service.resource_billing_service as billing

    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _BillingAudioService(),
    )
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._charge_audio_usage",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("billing down")),
    )

    tool = TtsSpeakTool(account_id="acc-1")
    payload = json.loads(tool._run(text="你好"))

    assert payload["ok"] is True
    assert payload["audio_data_uri"].startswith("data:audio/mpeg;base64,")


def test_tts_speak_emits_artifacts_when_account_present(monkeypatch):
    """有账号时必须补 artifacts，让用户拿到可保存的音频文件。

    2026-12-04 产物链路审计：只回 base64 data URI 时前端没有附件卡，
    且 data URI 易超 60k 上限被截断，连模型都只拿到半截。
    """
    from types import SimpleNamespace

    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _FakeAudioService(),
    )
    # 隔离计费与文件中心
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._charge_audio_usage",
        lambda **kwargs: None,
    )

    saved_calls = {}

    class _FakeFileCenter:
        def save_generated_asset(self, account_id, *, filename, content, **kwargs):
            saved_calls["account_id"] = account_id
            saved_calls["filename"] = filename
            saved_calls["content"] = content
            return {
                "upload_file": SimpleNamespace(id="file-9", name=filename),
                "entry": None,
                "url": "https://cdn.local/audio.mp3",
            }

    import internal.core.tools.builtin_tools.providers.audio_tools.audio_tools as mod

    class _FakeInjector:
        def get(self, cls):
            return _FakeFileCenter()

    import app.http.module as module_mod

    monkeypatch.setattr(module_mod, "injector", _FakeInjector(), raising=False)

    tool = TtsSpeakTool(account_id="acc-1")
    result = json.loads(tool._run(text="你好", voice="alex"))

    assert result["ok"] is True
    assert result["audio_data_uri"].startswith("data:audio/mpeg;base64,")
    assert result["artifacts"][0]["url"] == "https://cdn.local/audio.mp3"
    assert result["artifacts"][0]["mime_type"] == "audio/mpeg"
    assert saved_calls["content"] == b"ID3audio"


def test_tts_speak_degrades_when_persist_fails(monkeypatch):
    """落库失败只能降级，不能把已生成的音频变成失败。"""
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._load_audio_service",
        lambda: _FakeAudioService(),
    )
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.audio_tools.audio_tools._charge_audio_usage",
        lambda **kwargs: None,
    )

    class _BoomInjector:
        def get(self, cls):
            raise RuntimeError("storage down")

    import app.http.module as module_mod

    monkeypatch.setattr(module_mod, "injector", _BoomInjector(), raising=False)

    result = json.loads(TtsSpeakTool(account_id="acc-1")._run(text="你好", voice="alex"))

    assert result["ok"] is True, "落库失败不能让音频交付失败"
    assert result["audio_data_uri"]
    assert "artifacts" not in result
