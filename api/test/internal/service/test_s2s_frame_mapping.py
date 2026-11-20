"""S2S 服务端帧 → 前端事件映射测试（_handle_s2s_frame）。"""

import asyncio
from uuid import uuid4

import pytest

from internal.service import doubao_realtime_protocol as protocol
from internal.service.realtime_voice_service import (
    RealtimeVoiceService,
    RealtimeVoiceSession,
)


def _session() -> RealtimeVoiceSession:
    return RealtimeVoiceSession(sid="sid-test", account_id=uuid4())


def _drain(session: RealtimeVoiceSession) -> list[tuple[str, dict]]:
    items = []
    while not session.queue.empty():
        item = session.queue.get_nowait()
        items.append((item["event"], item["data"]))
    return items


@pytest.mark.anyio
async def test_asr_response_emits_transcript_and_keeps_last_text():
    svc = RealtimeVoiceService()
    session = _session()
    frame = {
        "type": protocol.MSG_FULL_SERVER,
        "event": protocol.EVENT_ASR_RESPONSE,
        "payload": {"results": [{"text": "帮我查天气", "is_interim": False}]},
    }
    await svc._handle_s2s_frame(session, frame)
    events = _drain(session)
    assert events[0][0] == "rt.transcript"
    assert events[0][1]["text"] == "帮我查天气"
    assert session.s2s_last_asr_text == "帮我查天气"


@pytest.mark.anyio
async def test_asr_info_emits_barge_in_and_listening():
    svc = RealtimeVoiceService()
    session = _session()
    await svc._handle_s2s_frame(
        session, {"type": protocol.MSG_FULL_SERVER, "event": protocol.EVENT_ASR_INFO, "payload": {}}
    )
    events = _drain(session)
    assert [e[0] for e in events] == ["rt.barge-in", "rt.state"]
    assert events[1][1]["state"] == "listening"


@pytest.mark.anyio
async def test_asr_info_is_ignored_when_paused():
    svc = RealtimeVoiceService()
    session = _session()
    session.paused = True
    await svc._handle_s2s_frame(
        session, {"type": protocol.MSG_FULL_SERVER, "event": protocol.EVENT_ASR_INFO, "payload": {}}
    )
    assert _drain(session) == []


@pytest.mark.anyio
async def test_chat_response_emits_agent_with_source():
    svc = RealtimeVoiceService()
    session = _session()
    await svc._handle_s2s_frame(
        session,
        {
            "type": protocol.MSG_FULL_SERVER,
            "event": protocol.EVENT_CHAT_RESPONSE,
            "payload": {"content": "你好呀"},
        },
    )
    events = _drain(session)
    assert events == [("rt.agent", {"delta": "你好呀", "source": "s2s"})]


@pytest.mark.anyio
async def test_tts_audio_maps_to_pcm_base64():
    svc = RealtimeVoiceService()
    session = _session()
    await svc._handle_s2s_frame(
        session,
        {"type": protocol.MSG_AUDIO_SERVER, "event": protocol.EVENT_TTS_RESPONSE, "payload": b"\x00\x01"},
    )
    events = _drain(session)
    assert events[0][0] == "rt.pcm"
    assert events[0][1]["sample_rate"] == 24000
    assert events[0][1]["audio"]  # base64 非空


@pytest.mark.anyio
async def test_tts_ended_emits_turn_complete():
    svc = RealtimeVoiceService()
    session = _session()
    await svc._handle_s2s_frame(
        session, {"type": protocol.MSG_FULL_SERVER, "event": protocol.EVENT_TTS_ENDED, "payload": {}}
    )
    events = _drain(session)
    assert [e[0] for e in events] == ["rt.state", "rt.turn-complete"]


@pytest.mark.anyio
async def test_dialog_error_emits_rt_error():
    svc = RealtimeVoiceService()
    session = _session()
    await svc._handle_s2s_frame(
        session,
        {
            "type": protocol.MSG_FULL_SERVER,
            "event": protocol.EVENT_SESSION_FAILED,
            "payload": {"error": "InvalidSpeaker"},
        },
    )
    events = _drain(session)
    assert events[0][0] == "rt.error"
    assert "InvalidSpeaker" in events[0][1]["message"]


@pytest.mark.anyio
async def test_chat_utterance_does_not_handoff(monkeypatch):
    svc = RealtimeVoiceService()
    session = _session()
    session.mode = "doubao_s2s"
    # 模拟已连接（handoff 需要 s2s_client 非 None）
    session.s2s_client = object()
    await svc._handle_s2s_frame(
        session,
        {"type": protocol.MSG_FULL_SERVER, "event": protocol.EVENT_ASR_ENDED, "payload": {}},
    )
    # 无 transcript → 不 handoff；队列只有 thinking
    events = _drain(session)
    assert [e[0] for e in events] == ["rt.state"]
    assert session.agent_task is None


@pytest.mark.anyio
async def test_task_utterance_triggers_handoff(monkeypatch):
    """任务型语句：打断 S2S + 创建 Agent 任务；闲聊不触发。"""
    svc = RealtimeVoiceService()
    session = _session()
    calls = {"interrupt": 0, "agent": ""}

    class FakeClient:
        async def interrupt(self):
            calls["interrupt"] += 1

    session.s2s_client = FakeClient()

    async def fake_run(session_ref, text):
        calls["agent"] = text

    monkeypatch.setattr(svc, "_run_agent_for_voice", fake_run)
    await svc._maybe_handoff_to_agent(session, "帮我查一下明天北京的天气")
    await asyncio.sleep(0)
    assert calls["interrupt"] == 1
    assert calls["agent"] == "帮我查一下明天北京的天气"
    events = _drain(session)
    assert events[0][0] == "rt.barge-in"
    assert events[1] == ("rt.state", {"state": "thinking", "text": "帮我查一下明天北京的天气"})


@pytest.mark.anyio
async def test_chat_utterance_does_not_trigger_handoff(monkeypatch):
    svc = RealtimeVoiceService()
    session = _session()
    calls = {"interrupt": 0}

    class FakeClient:
        async def interrupt(self):
            calls["interrupt"] += 1

    session.s2s_client = FakeClient()

    async def fake_run(session_ref, text):  # pragma: no cover - 不应被调用
        raise AssertionError("chat 不应触发 Agent")

    monkeypatch.setattr(svc, "_run_agent_for_voice", fake_run)
    await svc._maybe_handoff_to_agent(session, "你今天心情怎么样")
    assert calls["interrupt"] == 0
    assert _drain(session) == []


@pytest.mark.anyio
async def test_handoff_skipped_when_agent_busy(monkeypatch):
    svc = RealtimeVoiceService()
    session = _session()
    session.s2s_client = object()
    session.agent_busy = True
    calls = {"interrupt": 0}

    class FakeClient:
        async def interrupt(self):
            calls["interrupt"] += 1

    session.s2s_client = FakeClient()
    await svc._maybe_handoff_to_agent(session, "帮我记一笔 35 元")
    assert calls["interrupt"] == 0
