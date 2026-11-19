"""豆包端到端实时语音（S2S）WebSocket 二进制协议编解码。

协议来源：https://docs.volcengine.com/docs/6561/1594356

帧结构（4 字节 header + optional + payload size + payload）：

- byte0: 高 4 位协议版本（固定 0b0001），低 4 位 header 长度（固定 0b0001，即 4 字节）
- byte1: 高 4 位 message type，低 4 位 message type specific flags
- byte2: 高 4 位序列化方式（0b0000 Raw / 0b0001 JSON），低 4 位压缩（0b0000 无压缩）
- byte3: 保留

message type：
- 0b0001 Full-client request（客户端文本事件）
- 0b1001 Full-server response（服务端文本事件）
- 0b0010 Audio-only request（客户端音频）
- 0b1011 Audio-only response（服务端音频）
- 0b1111 Error information

本模块只做纯函数编解码，不建连接、不读配置，便于单测与复用。
"""

from __future__ import annotations

import json
import struct
from typing import Any

PROTOCOL_VERSION = 0b0001
HEADER_SIZE = 0b0001

MSG_FULL_CLIENT = 0b0001
MSG_AUDIO_CLIENT = 0b0010
MSG_FULL_SERVER = 0b1001
MSG_AUDIO_SERVER = 0b1011
MSG_ERROR = 0b1111

FLAG_WITH_EVENT = 0b0100

SER_RAW = 0b0000
SER_JSON = 0b0001

# ---------------------------------------------------------------------------
# 客户端事件
# ---------------------------------------------------------------------------
EVENT_START_CONNECTION = 1
EVENT_FINISH_CONNECTION = 2
EVENT_START_SESSION = 100
EVENT_FINISH_SESSION = 102
EVENT_TASK_REQUEST = 200  # 音频上行
EVENT_UPDATE_CONFIG = 201
EVENT_SAY_HELLO = 300
EVENT_END_ASR = 400
EVENT_CHAT_TTS_TEXT = 500
EVENT_CHAT_TEXT_QUERY = 501
EVENT_CHAT_RAG_TEXT = 502
EVENT_CONVERSATION_CREATE = 510
EVENT_CONVERSATION_UPDATE = 511
EVENT_CONVERSATION_RETRIEVE = 512
EVENT_CONVERSATION_TRUNCATE = 513
EVENT_CONVERSATION_DELETE = 514
EVENT_CLIENT_INTERRUPT = 515

# ---------------------------------------------------------------------------
# 服务端事件
# ---------------------------------------------------------------------------
EVENT_CONNECTION_STARTED = 50
EVENT_CONNECTION_FAILED = 51
EVENT_CONNECTION_FINISHED = 52
EVENT_SESSION_STARTED = 150
EVENT_SESSION_FINISHED = 152
EVENT_SESSION_FAILED = 153
EVENT_USAGE_RESPONSE = 154
EVENT_CONFIG_UPDATED = 251
EVENT_TTS_SENTENCE_START = 350
EVENT_TTS_SENTENCE_END = 351
EVENT_TTS_RESPONSE = 352  # 音频
EVENT_TTS_ENDED = 359
EVENT_ASR_INFO = 450
EVENT_ASR_RESPONSE = 451
EVENT_ASR_ENDED = 459
EVENT_CHAT_RESPONSE = 550
EVENT_CHAT_TEXT_QUERY_CONFIRMED = 553
EVENT_CHAT_ENDED = 559
EVENT_CONVERSATION_CREATED = 567
EVENT_CONVERSATION_UPDATED = 568
EVENT_CONVERSATION_RETRIEVED = 569
EVENT_CONVERSATION_TRUNCATED = 570
EVENT_CONVERSATION_DELETED = 571
EVENT_DIALOG_COMMON_ERROR = 599

# TTS 结束事件里识别到用户退出意图的状态码
STATUS_USER_EXIT = "20000002"


class ProtocolError(ValueError):
    """帧结构非法或无法解析。"""


def _header(message_type: int, flags: int, serialization: int = SER_JSON) -> bytes:
    return bytes([
        (PROTOCOL_VERSION << 4) | HEADER_SIZE,
        (message_type << 4) | flags,
        (serialization << 4) | 0b0000,
        0x00,
    ])


def encode_event(
    event: int,
    payload: dict[str, Any] | None = None,
    session_id: str = "",
) -> bytes:
    """编码客户端文本事件帧。"""
    body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8")
    out = bytearray(_header(MSG_FULL_CLIENT, FLAG_WITH_EVENT))
    out += struct.pack(">i", int(event))
    if session_id:
        sid_bytes = session_id.encode("utf-8")
        out += struct.pack(">i", len(sid_bytes))
        out += sid_bytes
    out += struct.pack(">i", len(body))
    out += body
    return bytes(out)


def encode_audio(audio: bytes, session_id: str, event: int = EVENT_TASK_REQUEST) -> bytes:
    """编码客户端音频帧（Raw 二进制负载）。"""
    if not audio:
        return b""
    out = bytearray(_header(MSG_AUDIO_CLIENT, FLAG_WITH_EVENT, serialization=SER_RAW))
    out += struct.pack(">i", int(event))
    sid_bytes = session_id.encode("utf-8")
    out += struct.pack(">i", len(sid_bytes))
    out += sid_bytes
    out += struct.pack(">i", len(audio))
    out += audio
    return bytes(out)


def decode_frame(data: bytes) -> dict[str, Any]:
    """解析服务端帧。

    返回字典：
    - ``type``: message type（int）
    - ``event``: 事件 ID（仅带 event 的帧）
    - ``session_id``: 会话 ID（服务端响应帧）
    - ``payload``: JSON 解码后的对象，或音频 bytes
    - ``error_code`` / ``error_message``: 错误帧专用
    """
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 4:
        raise ProtocolError("frame too short")
    raw = bytes(data)
    message_type = raw[1] >> 4
    flags = raw[1] & 0x0F
    serialization = raw[2] >> 4
    offset = 4

    result: dict[str, Any] = {"type": message_type, "event": None, "session_id": "", "payload": None}

    event: int | None = None
    if flags & FLAG_WITH_EVENT:
        if len(raw) < offset + 4:
            raise ProtocolError("missing event field")
        event = struct.unpack(">i", raw[offset:offset + 4])[0]
        offset += 4
    result["event"] = event

    if message_type == MSG_ERROR:
        if len(raw) < offset + 4:
            raise ProtocolError("missing error code")
        error_code = struct.unpack(">i", raw[offset:offset + 4])[0]
        offset += 4
        if len(raw) < offset + 4:
            raise ProtocolError("missing error message length")
        msg_len = struct.unpack(">i", raw[offset:offset + 4])[0]
        offset += 4
        result["error_code"] = error_code
        result["error_message"] = raw[offset:offset + msg_len].decode("utf-8", errors="ignore")
        return result

    # session id 判定：
    # - 服务端响应（文本/音频）一律带 session id；
    # - 客户端音频帧带 session id；
    # - 客户端文本事件里只有 Connect 类（StartConnection=1 / FinishConnection=2）不带。
    has_session_id = message_type in (MSG_FULL_SERVER, MSG_AUDIO_SERVER, MSG_AUDIO_CLIENT)
    if message_type == MSG_FULL_CLIENT:
        has_session_id = event not in (EVENT_START_CONNECTION, EVENT_FINISH_CONNECTION)
    if has_session_id:
        if len(raw) < offset + 4:
            raise ProtocolError("missing session id length")
        sid_len = struct.unpack(">i", raw[offset:offset + 4])[0]
        offset += 4
        if sid_len < 0 or len(raw) < offset + sid_len:
            raise ProtocolError("missing session id")
        result["session_id"] = raw[offset:offset + sid_len].decode("utf-8", errors="ignore")
        offset += sid_len

    if len(raw) < offset + 4:
        raise ProtocolError("missing payload length")
    payload_len = struct.unpack(">i", raw[offset:offset + 4])[0]
    offset += 4
    if payload_len < 0 or len(raw) < offset + payload_len:
        raise ProtocolError("payload truncated")
    payload = raw[offset:offset + payload_len]
    if serialization == SER_JSON:
        try:
            result["payload"] = json.loads(payload) if payload else {}
        except (TypeError, ValueError):
            result["payload"] = {}
    else:
        result["payload"] = payload
    return result


def is_success_event(frame: dict[str, Any], event: int) -> bool:
    return frame.get("type") == MSG_FULL_SERVER and frame.get("event") == event


def extract_asr_text(frame: dict[str, Any]) -> tuple[str, bool]:
    """从 ASRResponse(451) 提取 (文本, 是否最终结果)。"""
    payload = frame.get("payload") or {}
    results = payload.get("results") if isinstance(payload, dict) else None
    if not results:
        return "", True
    text = "".join(str(item.get("text") or "") for item in results if isinstance(item, dict))
    interim = any(bool(item.get("is_interim")) for item in results if isinstance(item, dict))
    return text, not interim
