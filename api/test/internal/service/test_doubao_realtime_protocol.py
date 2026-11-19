"""豆包端到端实时语音协议编解码测试。

参考文档：https://docs.volcengine.com/docs/6561/1594356
官方给出的 StartConnection 帧字节：``[17 20 16 0 0 0 0 1 0 0 0 2 123 125]``
"""

import struct

import pytest

from internal.service.doubao_realtime_client import resample_pcm16
from internal.service.doubao_realtime_protocol import (
    EVENT_ASR_RESPONSE,
    EVENT_START_CONNECTION,
    EVENT_START_SESSION,
    EVENT_TASK_REQUEST,
    MSG_AUDIO_SERVER,
    MSG_ERROR,
    MSG_FULL_SERVER,
    ProtocolError,
    decode_frame,
    encode_audio,
    encode_event,
    extract_asr_text,
)


def test_start_connection_frame_matches_official_sample() -> None:
    frame = encode_event(EVENT_START_CONNECTION, {})
    assert list(frame) == [17, 20, 16, 0, 0, 0, 0, 1, 0, 0, 0, 2, 123, 125]


def test_start_session_frame_carries_session_id_and_json_payload() -> None:
    session_id = "75a6126e-427f-49a1-a2c1-621143cb9db3"
    frame = encode_event(
        EVENT_START_SESSION,
        {"dialog": {"bot_name": "豆包", "dialog_id": "", "extra": None}},
        session_id,
    )
    # header 之后的 event 字段
    assert struct.unpack(">i", frame[4:8])[0] == EVENT_START_SESSION
    # session id 长度 + session id
    assert struct.unpack(">i", frame[8:12])[0] == len(session_id)
    assert frame[12:12 + len(session_id)].decode() == session_id
    # 解析回来
    decoded = decode_frame(frame)
    assert decoded["event"] == EVENT_START_SESSION
    assert decoded["session_id"] == session_id
    assert decoded["payload"]["dialog"]["bot_name"] == "豆包"


def test_audio_frame_encodes_raw_payload() -> None:
    audio = b"\x01\x02" * 160
    frame = encode_audio(audio, "sid-1")
    assert frame[1] >> 4 == 0b0010  # Audio-only request
    assert frame[2] >> 4 == 0b0000  # Raw
    decoded = decode_frame(frame)
    assert decoded["event"] == EVENT_TASK_REQUEST
    assert decoded["session_id"] == "sid-1"
    assert decoded["payload"] == audio


def test_decode_server_audio_response() -> None:
    payload = b"OggS" + b"\x00" * 32
    sid = "3c791a7d-227a-4446-993b-24f9e302cc98"
    body = bytearray([17, (MSG_AUDIO_SERVER << 4) | 0b0100, 0, 0])
    body += struct.pack(">i", 352)
    body += struct.pack(">i", len(sid)) + sid.encode()
    body += struct.pack(">i", len(payload)) + payload
    decoded = decode_frame(bytes(body))
    assert decoded["type"] == MSG_AUDIO_SERVER
    assert decoded["event"] == 352
    assert decoded["payload"] == payload


def test_decode_error_frame() -> None:
    message = "quota exceeded".encode()
    body = bytearray([17, (MSG_ERROR << 4) | 0b0100, 0, 0])
    body += struct.pack(">i", 599)
    body += struct.pack(">i", 45000001)
    body += struct.pack(">i", len(message)) + message
    decoded = decode_frame(bytes(body))
    assert decoded["type"] == MSG_ERROR
    assert decoded["error_code"] == 45000001
    assert decoded["error_message"] == "quota exceeded"


def test_decode_truncated_frame_raises() -> None:
    with pytest.raises(ProtocolError):
        decode_frame(b"\x11\x14")


def test_extract_asr_text_prefers_final_flag() -> None:
    frame = {
        "type": MSG_FULL_SERVER,
        "event": EVENT_ASR_RESPONSE,
        "payload": {"results": [{"text": "你好", "is_interim": True}]},
    }
    text, final = extract_asr_text(frame)
    assert text == "你好"
    assert final is False
    frame["payload"]["results"][0]["is_interim"] = False
    text, final = extract_asr_text(frame)
    assert text == "你好"
    assert final is True


def test_resample_same_rate_is_identity() -> None:
    pcm = struct.pack("<4h", 1, 2, 3, 4)
    assert resample_pcm16(pcm, 16000, 16000) == pcm


def test_resample_down_samples_half() -> None:
    pcm = struct.pack("<10h", *range(10))
    out = resample_pcm16(pcm, 32000, 16000)
    assert len(out) == 5 * 2
    values = struct.unpack("<5h", out)
    # 线性插值：取 0,2,4,6,8 附近的采样
    assert values[0] == 0
    assert values[1] == 2
    assert values[2] == 4
