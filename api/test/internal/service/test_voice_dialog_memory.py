"""语音对话上下文延续（dialog_id 持久化）测试。"""

from internal.service.realtime_voice_service import (
    RealtimeVoiceService,
    _VOICE_DIALOG_TTL_SECONDS,
)


class _FakeRedis:
    def __init__(self, initial: dict[str, bytes] | None = None) -> None:
        self.data = dict(initial or {})
        self.calls: list[tuple] = []

    def get(self, key):
        self.calls.append(("get", key))
        return self.data.get(key)

    def setex(self, key, ttl, value):
        self.calls.append(("setex", key, ttl, value))
        self.data[key] = str(value).encode()


def test_load_returns_empty_without_redis(monkeypatch):
    monkeypatch.setattr(RealtimeVoiceService, "_voice_redis", staticmethod(lambda: None))
    assert RealtimeVoiceService._load_voice_dialog_id("acc-1") == ""


def test_load_decodes_bytes(monkeypatch):
    fake = _FakeRedis({"voice:dialog:acc-1": b"dialog-abc"})
    monkeypatch.setattr(RealtimeVoiceService, "_voice_redis", staticmethod(lambda: fake))
    assert RealtimeVoiceService._load_voice_dialog_id("acc-1") == "dialog-abc"


def test_save_uses_ttl(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(RealtimeVoiceService, "_voice_redis", staticmethod(lambda: fake))
    RealtimeVoiceService._save_voice_dialog_id("acc-1", "dialog-xyz")
    assert fake.data["voice:dialog:acc-1"] == b"dialog-xyz"
    call = next(c for c in fake.calls if c[0] == "setex")
    assert call[2] == _VOICE_DIALOG_TTL_SECONDS


def test_save_ignores_empty_values(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(RealtimeVoiceService, "_voice_redis", staticmethod(lambda: fake))
    RealtimeVoiceService._save_voice_dialog_id("", "dialog")
    RealtimeVoiceService._save_voice_dialog_id("acc-1", "")
    assert fake.calls == []


def test_load_ignores_empty_account(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(RealtimeVoiceService, "_voice_redis", staticmethod(lambda: fake))
    assert RealtimeVoiceService._load_voice_dialog_id("") == ""
    assert fake.calls == []
