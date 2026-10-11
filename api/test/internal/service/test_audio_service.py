from types import SimpleNamespace
from uuid import uuid4

import pytest
import requests
from io import BytesIO
from werkzeug.datastructures import FileStorage

from internal.entity.app_entity import AppStatus
from internal.entity.conversation_entity import InvokeFrom
from internal.exception import FailException, NotFoundException
from internal.service.audio_service import AudioService


class _DummyResponse:
    def __init__(self, chunks=None, raise_error=False):
        self._chunks = chunks or []
        self._raise_error = raise_error
        self.closed = False

    def iter_content(self, chunk_size=1024):
        if self._raise_error:
            raise RuntimeError("stream failed")
        for chunk in self._chunks:
            yield chunk

    def close(self):
        self.closed = True


def test_split_sentences_chinese_and_english():
    text = "你好世界。这是第二句！How are you? Fine thanks."
    sentences = AudioService.split_sentences(text)
    assert "你好世界。" in sentences
    assert "这是第二句！" in sentences
    assert "How are you?" in sentences
    assert "Fine thanks." in sentences


def test_split_sentences_caps_long_fragment():
    long_text = "这是一段非常长的内容，" + "继续填充。" * 40
    sentences = AudioService.split_sentences(long_text, max_length=60)
    assert all(len(s) <= 60 for s in sentences)
    assert len(sentences) > 1


def test_sanitize_tts_text_strips_markdown_and_emoji():
    raw = "## 🧹 清理计划\n\n- **临时文件**：已清理 1.2GB\n| 类型 | 状态 |\n| --- | --- |\n| 缓存 | 完成 |\n\n[详情](https://example.com)"
    clean = AudioService.sanitize_tts_text(raw)
    assert "🧹" not in clean
    assert "##" not in clean
    assert "**" not in clean
    assert "|" not in clean
    assert "https://" not in clean
    assert "清理计划" in clean
    assert "临时文件" in clean
    assert "类型，状态" in clean


def test_text_to_audio_sentences_streams_per_sentence(monkeypatch):
    service = _build_service()
    service._create_tts_response = lambda text, voice: _DummyResponse(chunks=[b"audio"])
    events = list(service.text_to_audio_sentences(None, "第一句。第二句！", object()))
    assert any('event: tts_sentence' in event for event in events)
    assert any('event: tts_end' in event for event in events)


class _FakeSession:
    def __init__(self, handler):
        self._handler = handler
        self.trust_env = False

    def post(self, url, **kwargs):
        return self._handler(url, **kwargs)


def _build_service():
    return AudioService(
        db=SimpleNamespace(),
        app_service=SimpleNamespace(),
    )


@pytest.fixture(autouse=True)
def _clear_audio_session_cache():
    AudioService._get_requests_session.cache_clear()
    yield
    AudioService._get_requests_session.cache_clear()


@pytest.fixture(autouse=True)
def _mock_siliconflow_credentials(monkeypatch):
    """默认 mock 数据库凭证查询，避免测试触发真实数据库访问。"""
    from internal.service.language_model_service import LanguageModelService

    def _fake_get_creds(cls, provider=None, model_type=None):
        if provider == "SiliconFlow":
            return {
                "api_key": "test-key",
                "base_url": "https://api.example.com/v1",
                "model": (
                    "TeleAI/TeleSpeechASR"
                    if model_type == "asr"
                    else "fnlp/MOSS-TTSD-v0.5"
                ),
                "provider": "SiliconFlow",
            }
        return {}

    monkeypatch.setattr(
        LanguageModelService,
        "get_provider_credentials",
        classmethod(_fake_get_creds),
    )


class TestAudioService:
    def test_validate_siliconflow_config_should_report_missing_keys(self, monkeypatch):
        from internal.service.language_model_service import LanguageModelService

        monkeypatch.setattr(
            LanguageModelService,
            "get_provider_credentials",
            classmethod(lambda cls, provider=None, model_type=None: {}),
        )

        with pytest.raises(FailException) as exc_info:
            AudioService._resolve_siliconflow_credentials()

        message = str(exc_info.value)
        assert "api_key" in message
        assert "base_url" in message

    def test_audio_to_text_should_call_asr_endpoint_and_trim_text(self, monkeypatch):
        service = _build_service()
        captured = {}

        class _Response:
            def raise_for_status(self):
                return None

            @staticmethod
            def json():
                return {"text": "  hello world  "}

        def _fake_post(url, **kwargs):
            captured["url"] = url
            captured["kwargs"] = kwargs
            return _Response()

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )
        audio = FileStorage(stream=BytesIO(b"wav-data"), filename="voice.wav")

        text = service.audio_to_text(audio)

        assert text == "hello world"
        assert captured["url"] == "https://api.example.com/v1/audio/transcriptions"
        assert captured["kwargs"]["data"]["model"] == "TeleAI/TeleSpeechASR"
        assert "language" not in captured["kwargs"]["data"]
        assert captured["kwargs"]["timeout"] == 60

    def test_audio_to_text_should_query_asr_model_type(self, monkeypatch):
        from internal.service.language_model_service import LanguageModelService

        service = _build_service()
        captured = {}

        def _fake_get_creds(cls, provider=None, model_type=None):
            captured["provider"] = provider
            captured["model_type"] = model_type
            return {
                "api_key": "test-key",
                "base_url": "https://api.example.com/v1",
                "model": "TeleAI/TeleSpeechASR",
                "provider": "SiliconFlow",
            }

        monkeypatch.setattr(
            LanguageModelService,
            "get_provider_credentials",
            classmethod(_fake_get_creds),
        )

        class _Response:
            def raise_for_status(self):
                return None

            @staticmethod
            def json():
                return {"text": "hello"}

        def _fake_post(url, **kwargs):
            return _Response()

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )
        audio = FileStorage(stream=BytesIO(b"wav-data"), filename="voice.wav")

        service.audio_to_text(audio)

        assert captured == {"provider": "SiliconFlow", "model_type": "asr"}

    def test_audio_to_text_should_pass_language_hint(self, monkeypatch):
        service = _build_service()
        captured = {}

        class _Response:
            def raise_for_status(self):
                return None

            @staticmethod
            def json():
                return {"text": "hello"}

        def _fake_post(url, **kwargs):
            captured["kwargs"] = kwargs
            return _Response()

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )
        audio = FileStorage(stream=BytesIO(b"wav-data"), filename="voice.wav")

        service.audio_to_text(audio, language="zh")

        assert captured["kwargs"]["data"]["language"] == "zh"

    def test_audio_to_text_should_use_gpt_transcribe_model_when_provider_requested(self, monkeypatch):
        service = _build_service()
        captured = {}

        class _Response:
            def raise_for_status(self):
                return None

            @staticmethod
            def json():
                return {"text": "hello"}

        def _fake_post(url, **kwargs):
            captured["kwargs"] = kwargs
            return _Response()

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )
        audio = FileStorage(stream=BytesIO(b"wav-data"), filename="voice.wav")

        service.audio_to_text(audio, provider="gpt_transcribe")

        assert captured["kwargs"]["data"]["model"] == "OpenAI/whisper-large-v3"

    def test_audio_to_text_should_prefer_admin_configured_model_over_env(self, monkeypatch):
        """admin 配置的 ASR 模型优先于 env 开关（2026-10-11 反转：原 env 覆盖 admin 配置）。"""
        monkeypatch.setenv("GPT_TRANSCRIBE_ENABLED", "1")
        service = _build_service()
        captured = {}

        class _Response:
            def raise_for_status(self):
                return None

            @staticmethod
            def json():
                return {"text": "hello"}

        def _fake_post(url, **kwargs):
            captured["kwargs"] = kwargs
            return _Response()

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )
        audio = FileStorage(stream=BytesIO(b"wav-data"), filename="voice.wav")

        service.audio_to_text(audio)

        # _build_service 的凭证里已配置 ASR 模型（TeleAI/TeleSpeechASR）→ 以 admin 为准
        assert captured["kwargs"]["data"]["model"] == "TeleAI/TeleSpeechASR"

    def test_resolve_asr_model_priority_order(self, monkeypatch):
        """ASR 模型解析优先级：显式 model > provider 协议 > admin 配置 > env 兜底 > 内置默认。"""
        from internal.service.audio_service import AudioService

        monkeypatch.delenv("GPT_TRANSCRIBE_ENABLED", raising=False)
        monkeypatch.delenv("GPT_TRANSCRIBE_MODEL", raising=False)

        # 调用方显式指定最高优先
        assert AudioService._resolve_asr_model(
            provider="SiliconFlow", model="explicit-model", configured_model="admin-model"
        ) == "explicit-model"
        # provider 即 OpenAI 转写协议：模型名取 env 或内置默认
        assert AudioService._resolve_asr_model(provider="gpt_transcribe") == "OpenAI/whisper-large-v3"
        # admin 配置优先于 env 兜底
        assert AudioService._resolve_asr_model(configured_model="admin-model") == "admin-model"
        # admin 未配置 + env 开关打开 → env 兜底
        monkeypatch.setenv("GPT_TRANSCRIBE_ENABLED", "1")
        assert AudioService._resolve_asr_model() == "OpenAI/whisper-large-v3"
        # 都没配置 → 内置默认 ASR 模型
        monkeypatch.delenv("GPT_TRANSCRIBE_ENABLED", raising=False)
        assert AudioService._resolve_asr_model() == "TeleAI/TeleSpeechASR"

    def test_audio_to_text_should_respect_explicit_model(self, monkeypatch):
        service = _build_service()
        captured = {}

        class _Response:
            def raise_for_status(self):
                return None

            @staticmethod
            def json():
                return {"text": "hello"}

        def _fake_post(url, **kwargs):
            captured["kwargs"] = kwargs
            return _Response()

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )
        audio = FileStorage(stream=BytesIO(b"wav-data"), filename="voice.wav")

        service.audio_to_text(audio, provider="gpt_transcribe", model="custom/asr")

        assert captured["kwargs"]["data"]["model"] == "custom/asr"

    def test_audio_to_text_should_respect_gpt_transcribe_model_env(self, monkeypatch):
        monkeypatch.setenv("GPT_TRANSCRIBE_MODEL", "custom/gpt-transcribe")
        service = _build_service()
        captured = {}

        class _Response:
            def raise_for_status(self):
                return None

            @staticmethod
            def json():
                return {"text": "hello"}

        def _fake_post(url, **kwargs):
            captured["kwargs"] = kwargs
            return _Response()

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )
        audio = FileStorage(stream=BytesIO(b"wav-data"), filename="voice.wav")

        service.audio_to_text(audio, provider="gpt-transcribe")

        assert captured["kwargs"]["data"]["model"] == "custom/gpt-transcribe"

    def test_audio_to_text_should_raise_when_audio_is_empty(self):
        service = _build_service()
        audio = FileStorage(stream=BytesIO(b""), filename="empty.wav")

        with pytest.raises(FailException):
            service.audio_to_text(audio)

    def test_audio_to_text_should_raise_when_siliconflow_config_missing(self, monkeypatch):
        from internal.service.language_model_service import LanguageModelService

        service = _build_service()
        monkeypatch.setattr(
            LanguageModelService,
            "get_provider_credentials",
            classmethod(lambda cls, provider=None, model_type=None: {}),
        )
        audio = FileStorage(stream=BytesIO(b"wav-data"), filename="voice.wav")

        with pytest.raises(FailException, match="语音服务配置缺失"):
            service.audio_to_text(audio)

    def test_audio_to_text_should_wrap_request_error(self, monkeypatch):
        service = _build_service()
        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(
                lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("network-error"))
            ),
        )
        audio = FileStorage(stream=BytesIO(b"wav-data"), filename="voice.wav")

        with pytest.raises(FailException):
            service.audio_to_text(audio)

    def test_text_to_audio_should_raise_when_text_is_empty(self):
        service = _build_service()

        with pytest.raises(FailException):
            service.text_to_audio(message_id=None, text="   ", account=SimpleNamespace(id=uuid4()))

    def test_get_valid_message_should_raise_when_message_id_is_invalid(self):
        service = _build_service()

        with pytest.raises(NotFoundException):
            service._get_valid_message(message_id="bad-uuid", account=SimpleNamespace(id=uuid4()))

    def test_message_to_audio_should_raise_when_answer_is_empty(self, monkeypatch):
        service = _build_service()
        message = SimpleNamespace(id=uuid4(), answer="   ")
        conversation = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(service, "_get_valid_message", lambda *_args, **_kwargs: (message, conversation))

        with pytest.raises(NotFoundException):
            service.message_to_audio(uuid4(), SimpleNamespace(id=uuid4()))

    def test_message_to_audio_should_resolve_voice_then_stream(self, monkeypatch):
        service = _build_service()
        message = SimpleNamespace(id=uuid4(), answer="hello world")
        conversation = SimpleNamespace(id=uuid4())
        account = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(service, "_get_valid_message", lambda *_args, **_kwargs: (message, conversation))
        monkeypatch.setattr(service, "_resolve_voice", lambda *_args, **_kwargs: "anna")
        captures = {}
        monkeypatch.setattr(
            service,
            "_create_tts_response",
            lambda input_text, voice: captures.update({"input_text": input_text, "voice": voice}) or "resp",
        )
        monkeypatch.setattr(
            service,
            "_stream_tts_response",
            lambda response, common_data: iter([f"{response}:{common_data['conversation_id']}:{common_data['message_id']}"]),
        )

        events = list(service.message_to_audio(message.id, account))

        assert captures["input_text"] == "hello world"
        assert captures["voice"] == "anna"
        assert events == [f"resp:{conversation.id}:{message.id}"]

    def test_text_to_audio_should_use_default_context_when_message_id_missing(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        captures = {}
        monkeypatch.setattr(
            service,
            "_create_tts_response",
            lambda input_text, voice: captures.update({"input_text": input_text, "voice": voice}) or "resp",
        )
        monkeypatch.setattr(
            service,
            "_stream_tts_response",
            lambda response, common_data: iter([f"{response}:{common_data['conversation_id']}:{common_data['message_id']}"]),
        )

        events = list(service.text_to_audio(message_id=None, text="  播放这段文字  ", account=account))

        assert captures["input_text"] == "播放这段文字"
        assert captures["voice"] == "anna"
        assert events == ["resp::"]

    def test_text_to_audio_should_resolve_context_when_message_id_provided(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        message = SimpleNamespace(id=uuid4(), answer="history")
        conversation = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(service, "_get_valid_message", lambda *_args, **_kwargs: (message, conversation))
        monkeypatch.setattr(service, "_resolve_voice", lambda *_args, **_kwargs: "diana")
        captures = {}
        monkeypatch.setattr(
            service,
            "_create_tts_response",
            lambda input_text, voice: captures.update({"input_text": input_text, "voice": voice}) or "resp",
        )
        monkeypatch.setattr(
            service,
            "_stream_tts_response",
            lambda response, common_data: iter([f"{response}:{common_data['conversation_id']}:{common_data['message_id']}"]),
        )

        events = list(service.text_to_audio(message_id=str(message.id), text="hello", account=account))

        assert captures["voice"] == "diana"
        assert events == [f"resp:{conversation.id}:{message.id}"]

    def test_get_valid_message_should_raise_when_message_not_accessible(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())

        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: None)
        with pytest.raises(NotFoundException):
            service._get_valid_message(message_id=uuid4(), account=account)

        foreign_message = SimpleNamespace(
            is_deleted=False,
            created_by=uuid4(),
            conversation=SimpleNamespace(is_deleted=False, created_by=account.id),
        )
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: foreign_message)
        with pytest.raises(NotFoundException):
            service._get_valid_message(message_id=uuid4(), account=account)

    def test_get_valid_message_should_raise_when_conversation_not_accessible(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        message = SimpleNamespace(
            is_deleted=False,
            created_by=account.id,
            conversation=None,
        )
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: message)

        with pytest.raises(NotFoundException):
            service._get_valid_message(message_id=uuid4(), account=account)

    def test_get_valid_message_should_return_message_and_conversation(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(is_deleted=False, created_by=account.id)
        message = SimpleNamespace(
            id=uuid4(),
            is_deleted=False,
            created_by=account.id,
            conversation=conversation,
        )
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: message)

        result_message, result_conversation = service._get_valid_message(message_id=message.id, account=account)

        assert result_message is message
        assert result_conversation is conversation

    def test_resolve_voice_should_raise_for_service_api_messages(self):
        service = _build_service()
        message = SimpleNamespace(invoke_from=InvokeFrom.SERVICE_API.value)

        with pytest.raises(NotFoundException):
            service._resolve_voice(
                message=message,
                conversation=SimpleNamespace(app_id=uuid4()),
                account=SimpleNamespace(id=uuid4()),
            )

    def test_resolve_voice_should_fallback_to_alex_when_voice_is_invalid(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(
            account_id=account.id,
            status=AppStatus.PUBLISHED.value,
            draft_app_config=SimpleNamespace(text_to_speech={"enable": True, "voice": "invalid-voice"}),
            app_config=SimpleNamespace(text_to_speech={"enable": True, "voice": "alex"}),
        )
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: app)

        voice = service._resolve_voice(
            message=SimpleNamespace(invoke_from=InvokeFrom.DEBUGGER.value),
            conversation=SimpleNamespace(app_id=uuid4()),
            account=account,
        )

        assert voice == "alex"

    def test_resolve_voice_should_raise_when_web_or_debug_app_not_found(self, monkeypatch):
        service = _build_service()
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: None)

        with pytest.raises(NotFoundException):
            service._resolve_voice(
                message=SimpleNamespace(invoke_from=InvokeFrom.WEB_APP.value),
                conversation=SimpleNamespace(app_id=uuid4()),
                account=SimpleNamespace(id=uuid4()),
            )

    def test_resolve_voice_should_raise_when_debugger_app_not_owned(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(
            account_id=uuid4(),
            status=AppStatus.PUBLISHED.value,
            draft_app_config=SimpleNamespace(text_to_speech={"enable": True, "voice": "alex"}),
            app_config=SimpleNamespace(text_to_speech={"enable": True, "voice": "alex"}),
        )
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: app)

        with pytest.raises(NotFoundException):
            service._resolve_voice(
                message=SimpleNamespace(invoke_from=InvokeFrom.DEBUGGER.value),
                conversation=SimpleNamespace(app_id=uuid4()),
                account=account,
            )

    def test_resolve_voice_should_raise_when_web_app_unpublished(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(
            account_id=account.id,
            status=AppStatus.DRAFT.value,
            draft_app_config=SimpleNamespace(text_to_speech={"enable": True, "voice": "alex"}),
            app_config=SimpleNamespace(text_to_speech={"enable": True, "voice": "alex"}),
        )
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: app)

        with pytest.raises(NotFoundException):
            service._resolve_voice(
                message=SimpleNamespace(invoke_from=InvokeFrom.WEB_APP.value),
                conversation=SimpleNamespace(app_id=uuid4()),
                account=account,
            )

    def test_resolve_voice_should_raise_when_text_to_speech_disabled(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(
            account_id=account.id,
            status=AppStatus.PUBLISHED.value,
            draft_app_config=SimpleNamespace(text_to_speech={"enable": True, "voice": "alex"}),
            app_config=SimpleNamespace(text_to_speech={"enable": False, "voice": "alex"}),
        )
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: app)

        with pytest.raises(FailException):
            service._resolve_voice(
                message=SimpleNamespace(invoke_from=InvokeFrom.WEB_APP.value),
                conversation=SimpleNamespace(app_id=uuid4()),
                account=account,
            )

    def test_resolve_voice_should_use_assistant_agent_default_voice(self):
        service = _build_service()

        voice = service._resolve_voice(
            message=SimpleNamespace(invoke_from=InvokeFrom.ASSISTANT_AGENT.value),
            conversation=SimpleNamespace(app_id=uuid4()),
            account=SimpleNamespace(id=uuid4()),
        )

        assert voice == "anna"

    def test_resolve_voice_should_fallback_to_default_when_invoke_from_unknown(self):
        service = _build_service()

        voice = service._resolve_voice(
            message=SimpleNamespace(invoke_from="unknown-source"),
            conversation=SimpleNamespace(app_id=uuid4()),
            account=SimpleNamespace(id=uuid4()),
        )

        assert voice == "anna"

    def test_resolve_voice_should_return_valid_configured_voice(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(
            account_id=account.id,
            status=AppStatus.PUBLISHED.value,
            draft_app_config=SimpleNamespace(text_to_speech={"enable": True, "voice": "alex"}),
            app_config=SimpleNamespace(text_to_speech={"enable": True, "voice": "anna"}),
        )
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: app)

        voice = service._resolve_voice(
            message=SimpleNamespace(invoke_from=InvokeFrom.WEB_APP.value),
            conversation=SimpleNamespace(app_id=uuid4()),
            account=account,
        )

        assert voice == "anna"

    def test_stream_tts_response_should_emit_message_and_end_events(self):
        response = _DummyResponse(chunks=[b"a", b"b"], raise_error=False)
        common_data = {"conversation_id": "c1", "message_id": "m1", "audio": ""}

        events = list(AudioService._stream_tts_response(response=response, common_data=common_data))

        assert any(event.startswith("event: tts_message") for event in events)
        assert events[-1].startswith("event: tts_end")
        assert response.closed is True

    def test_stream_tts_response_should_emit_error_event_on_exception(self):
        response = _DummyResponse(chunks=[], raise_error=True)
        common_data = {"conversation_id": "c1", "message_id": "m1", "audio": ""}

        events = list(AudioService._stream_tts_response(response=response, common_data=common_data))

        assert any(event.startswith("event: tts_error") for event in events)
        assert response.closed is True

    def test_stream_tts_response_should_skip_empty_chunks(self):
        response = _DummyResponse(chunks=[b"", b"a"], raise_error=False)
        common_data = {"conversation_id": "c1", "message_id": "m1", "audio": ""}

        events = list(AudioService._stream_tts_response(response=response, common_data=common_data))

        message_events = [event for event in events if event.startswith("event: tts_message")]
        assert len(message_events) == 1
        assert events[-1].startswith("event: tts_end")

    def test_create_tts_response_should_raise_fail_exception_when_request_fails(self, monkeypatch):
        service = _build_service()
        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(
                lambda *_args, **_kwargs: (_ for _ in ()).throw(requests.exceptions.RequestException("boom"))
            ),
        )

        with pytest.raises(FailException):
            service._create_tts_response(input_text="hello", voice="alex")

    def test_create_tts_response_should_raise_when_siliconflow_config_missing(self, monkeypatch):
        from internal.service.language_model_service import LanguageModelService

        service = _build_service()
        monkeypatch.setattr(
            LanguageModelService,
            "get_provider_credentials",
            classmethod(lambda cls, provider=None, model_type=None: {}),
        )

        with pytest.raises(FailException, match="语音服务配置缺失"):
            service._create_tts_response(input_text="hello", voice="alex")

    def test_create_tts_response_should_raise_balance_insufficient_when_http_403(self, monkeypatch):
        service = _build_service()

        class _Response:
            status_code = 403

            @staticmethod
            def json():
                return {"message": "balance is insufficient"}

            def raise_for_status(self):
                raise requests.exceptions.HTTPError("forbidden", response=self)

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(lambda *_args, **_kwargs: _Response()),
        )

        with pytest.raises(FailException, match="余额不足"):
            service._create_tts_response(input_text="hello", voice="alex")

    def test_create_tts_response_should_raise_permission_denied_when_http_403_without_balance_message(self, monkeypatch):
        service = _build_service()

        class _Response:
            status_code = 403

            @staticmethod
            def json():
                return {"message": "forbidden by policy"}

            def raise_for_status(self):
                raise requests.exceptions.HTTPError("forbidden", response=self)

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(lambda *_args, **_kwargs: _Response()),
        )

        with pytest.raises(FailException, match="访问被拒绝"):
            service._create_tts_response(input_text="hello", voice="alex")

    def test_create_tts_response_should_raise_rate_limited_when_http_429(self, monkeypatch):
        service = _build_service()

        class _Response:
            status_code = 429

            @staticmethod
            def json():
                return {"message": "too many requests"}

            def raise_for_status(self):
                raise requests.exceptions.HTTPError("too-many-requests", response=self)

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(lambda *_args, **_kwargs: _Response()),
        )

        with pytest.raises(FailException, match="请求过于频繁"):
            service._create_tts_response(input_text="hello", voice="alex")

    def test_create_tts_response_should_keep_generic_message_for_unmapped_http_status(self, monkeypatch):
        service = _build_service()

        class _Response:
            status_code = 500

            @staticmethod
            def json():
                return {"message": "server error"}

            def raise_for_status(self):
                raise requests.exceptions.HTTPError("server-error", response=self)

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(lambda *_args, **_kwargs: _Response()),
        )

        with pytest.raises(FailException, match="文字转语音请求失败，请稍后重试"):
            service._create_tts_response(input_text="hello", voice="alex")

    def test_create_tts_response_should_fallback_to_generic_message_when_error_response_not_json(self, monkeypatch):
        service = _build_service()

        class _Response:
            status_code = 500

            @staticmethod
            def json():
                raise ValueError("not-json")

            def raise_for_status(self):
                raise requests.exceptions.HTTPError("server-error", response=self)

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(lambda *_args, **_kwargs: _Response()),
        )

        with pytest.raises(FailException, match="文字转语音请求失败，请稍后重试"):
            service._create_tts_response(input_text="hello", voice="alex")

    def test_create_tts_response_should_raise_access_denied_when_http_403_without_balance_message(self, monkeypatch):
        service = _build_service()

        class _Response:
            status_code = 403

            @staticmethod
            def json():
                return {"message": "permission denied"}

            def raise_for_status(self):
                raise requests.exceptions.HTTPError("forbidden", response=self)

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(lambda *_args, **_kwargs: _Response()),
        )

        with pytest.raises(FailException, match="访问被拒绝"):
            service._create_tts_response(input_text="hello", voice="alex")

    def test_create_tts_response_should_keep_default_message_when_http_error_body_not_json(self, monkeypatch):
        service = _build_service()

        class _Response:
            status_code = 403

            @staticmethod
            def json():
                raise ValueError("invalid json")

            def raise_for_status(self):
                raise requests.exceptions.HTTPError("forbidden", response=self)

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(lambda *_args, **_kwargs: _Response()),
        )

        with pytest.raises(FailException, match="文字转语音请求失败，请稍后重试"):
            service._create_tts_response(input_text="hello", voice="alex")

    def test_create_tts_response_should_return_response_when_request_succeeds(self, monkeypatch):
        service = _build_service()
        captures = {}

        class _Response:
            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size=1024):
                yield b"audio-data"

            def close(self):
                return None

        response = _Response()

        def _fake_post(url, **kwargs):
            captures["url"] = url
            captures["kwargs"] = kwargs
            return response

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )

        result = service._create_tts_response(input_text="hello", voice="anna")

        assert list(result.iter_content()) == [b"audio-data"]
        assert captures["url"] == "https://api.example.com/v1/audio/speech"
        assert captures["kwargs"]["json"]["model"] == "fnlp/MOSS-TTSD-v0.5"
        assert captures["kwargs"]["json"]["voice"] == "fnlp/MOSS-TTSD-v0.5:anna"
        assert captures["kwargs"]["stream"] is True
        assert "language" not in captures["kwargs"]["json"]
        assert captures["kwargs"]["json"]["input"] == "hello"

    def test_create_tts_response_should_fallback_to_default_model_when_tts_not_configured(self, monkeypatch):
        from internal.service.language_model_service import LanguageModelService

        service = _build_service()
        captures = {}

        def _fake_get_creds(cls, provider=None, model_type=None):
            if model_type == "tts":
                return {}
            return {
                "api_key": "test-key",
                "base_url": "https://api.example.com/v1",
                "model": "TeleAI/TeleSpeechASR",
                "provider": "SiliconFlow",
            }

        monkeypatch.setattr(
            LanguageModelService,
            "get_provider_credentials",
            classmethod(_fake_get_creds),
        )

        class _Response:
            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size=1024):
                yield b"audio-data"

            def close(self):
                return None

        def _fake_post(url, **kwargs):
            captures["kwargs"] = kwargs
            return _Response()

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )

        service._create_tts_response(input_text="hello", voice="alex")

        assert captures["kwargs"]["json"]["model"] == "fnlp/MOSS-TTSD-v0.5"

    def test_create_tts_response_should_pass_language_when_provided(self, monkeypatch):
        service = _build_service()
        captures = {}

        class _Response:
            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size=1024):
                yield b"audio-data"

            def close(self):
                return None

        def _fake_post(url, **kwargs):
            captures["kwargs"] = kwargs
            return _Response()

        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(_fake_post),
        )

        service._create_tts_response(input_text="hello", voice="anna", language="zh")

        assert captures["kwargs"]["json"]["language"] == "zh"

    def test_create_tts_response_should_raise_fail_exception_on_unexpected_error(self, monkeypatch):
        service = _build_service()
        monkeypatch.setattr(
            "internal.service.audio_service.requests.Session",
            lambda: _FakeSession(
                lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("boom"))
            ),
        )

        with pytest.raises(FailException):
            service._create_tts_response(input_text="hello", voice="alex")


# ── 带时间轴 ASR（自动字幕的时间码来源） ────────────────────────────────────
#
# 实测依据：SiliconFlow ASR 在 response_format=verbose_json 下返回
#   {"duration":..., "text":..., "segments":[{"start":0.04,"end":3.48,"text":"..."}]}
# 不传该参数时响应只有 text/duration/usage。
# 故本项目历史结论「ASR 无时间戳」是错的——只是从未请求过该字段。


def _asr_response(payload):
    class _Response:
        def raise_for_status(self):
            return None

        @staticmethod
        def json():
            return payload

    return _Response()


def _capture_transcription(monkeypatch, payload):
    captured = {}

    def _fake_post(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return _asr_response(payload)

    monkeypatch.setattr(
        "internal.service.audio_service.requests.Session",
        lambda: _FakeSession(_fake_post),
    )
    return captured


def test_audio_to_text_with_segments_requests_verbose_json(monkeypatch):
    captured = _capture_transcription(
        monkeypatch,
        {"text": "你好", "segments": [{"start": 0.0, "end": 1.0, "text": "你好"}]},
    )
    audio = FileStorage(stream=BytesIO(b"wav-data"), filename="v.wav")

    text, cues = _build_service().audio_to_text_with_segments(audio)

    assert text == "你好"
    assert cues == [{"start": 0.0, "end": 1.0, "text": "你好"}]
    # 关键：必须显式请求 verbose_json，否则服务端不会返回 segments
    assert captured["kwargs"]["data"]["response_format"] == "verbose_json"
    assert captured["url"] == "https://api.example.com/v1/audio/transcriptions"


def test_audio_to_text_does_not_send_response_format(monkeypatch):
    """既有纯文本接口的请求契约不得被时间戳改动污染（8+ 调用方依赖）。"""
    captured = _capture_transcription(monkeypatch, {"text": "hello"})
    audio = FileStorage(stream=BytesIO(b"wav-data"), filename="v.wav")

    _build_service().audio_to_text(audio)

    assert "response_format" not in captured["kwargs"]["data"]


def test_audio_to_text_with_segments_normalizes_dirty_segments(monkeypatch):
    """逐条容错：坏分段丢弃，好分段保留（一条坏数据不该毁掉整条时间轴）。"""
    _capture_transcription(
        monkeypatch,
        {
            "text": "全文",
            "segments": [
                {"start": 0.0, "end": 1.0, "text": "好"},
                {"start": 1.0, "end": 2.0, "text": "   "},      # 空文本
                {"start": "bad", "end": 3.0, "text": "坏时间"},
                {"start": 3.0, "end": 3.0, "text": "零长度"},   # end <= start
                {"start": -1.0, "end": 4.0, "text": "负起点"},
                "not-a-dict",
                {"start": 4.0, "end": 5.0, "text": "好2"},
            ],
        },
    )
    audio = FileStorage(stream=BytesIO(b"wav-data"), filename="v.wav")

    _, cues = _build_service().audio_to_text_with_segments(audio)

    assert [cue["text"] for cue in cues] == ["好", "好2"]


def test_audio_to_text_with_segments_tolerates_missing_segments_field(monkeypatch):
    """模型不支持时间戳时返回无 segments，应得到空列表而非异常。"""
    _capture_transcription(monkeypatch, {"text": "只有文本"})
    audio = FileStorage(stream=BytesIO(b"wav-data"), filename="v.wav")

    text, cues = _build_service().audio_to_text_with_segments(audio)

    assert text == "只有文本"
    assert cues == []


def test_audio_to_text_with_segments_raises_on_empty_audio():
    audio = FileStorage(stream=BytesIO(b""), filename="empty.wav")

    with pytest.raises(FailException):
        _build_service().audio_to_text_with_segments(audio)


def test_audio_to_text_with_segments_wraps_request_error(monkeypatch):
    monkeypatch.setattr(
        "internal.service.audio_service.requests.Session",
        lambda: _FakeSession(
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("network-error"))
        ),
    )
    audio = FileStorage(stream=BytesIO(b"wav-data"), filename="v.wav")

    with pytest.raises(FailException):
        _build_service().audio_to_text_with_segments(audio)
