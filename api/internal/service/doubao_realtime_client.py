"""豆包端到端实时语音（S2S）WebSocket 客户端。

只负责「连接 + 收发 + 会话生命周期」，事件如何映射到业务（Socket.IO 前端事件）
由调用方决定。协议细节见 ``doubao_realtime_protocol``。

鉴权（新版语音控制台 API Key，已实测）：
- ``X-Api-Key``：语音控制台 API Key
- ``X-Api-Resource-Id``：固定 ``volc.speech.dialog``
- ``X-Api-Connect-Id``：连接追踪 ID，可选但便于排查
注意：**不要**携带旧版 ``X-Api-App-Key`` 固定头，带上是 403。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import websockets

from internal.service.doubao_realtime_protocol import (
    EVENT_CHAT_TEXT_QUERY,
    EVENT_CHAT_TTS_TEXT,
    EVENT_CLIENT_INTERRUPT,
    EVENT_CONNECTION_STARTED,
    EVENT_FINISH_SESSION,
    EVENT_SESSION_STARTED,
    EVENT_START_CONNECTION,
    EVENT_START_SESSION,
    encode_audio,
    encode_event,
    decode_frame,
)

logger = logging.getLogger(__name__)

# ChatTTSText 分句长度：过长会让首包延迟变差，过短会碎
_TTS_TEXT_CHUNK = 40


def _split_for_tts(text: str) -> list[str]:
    """按标点切成小段，保证流式合成的首包延迟。"""
    normalized = str(text or "").strip()
    if not normalized:
        return []
    parts: list[str] = []
    buffer = ""
    for char in normalized:
        buffer += char
        if char in "。！？!?；;\n" or len(buffer) >= _TTS_TEXT_CHUNK:
            parts.append(buffer)
            buffer = ""
    if buffer.strip():
        parts.append(buffer)
    return [part for part in parts if part.strip()]

DEFAULT_WS_URL = "wss://openspeech.bytedance.com/api/v3/realtime/dialogue"
DEFAULT_RESOURCE_ID = "volc.speech.dialog"
DEFAULT_MODEL_VERSION = "1.2.1.1"  # O2.0：支持精品音色 + saturn_/S_ 克隆音色
SC_MODEL_VERSION = "2.2.0.0"  # SC2.0：角色扮演路线，支持 saturn_ 音色


class DoubaoRealtimeError(RuntimeError):
    """豆包实时语音连接或会话级错误。"""


async def _wait_for_event(ws, expected: int, timeout: float) -> dict[str, Any]:
    """等到指定服务端事件；中途的错误帧直接抛错。"""
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_event_loop().time()
        if remaining <= 0:
            raise DoubaoRealtimeError(f"等待事件 {expected} 超时")
        raw = await asyncio.wait_for(ws.recv(), remaining)
        frame = decode_frame(raw)
        if frame.get("type") == 0b1111:
            raise DoubaoRealtimeError(
                f"服务端错误 {frame.get('error_code')}: {frame.get('error_message')}"
            )
        event = frame.get("event")
        if event == expected:
            return frame
        if event in (51, 153, 599):
            payload = frame.get("payload") or {}
            raise DoubaoRealtimeError(
                f"服务端事件 {event} 失败: {payload.get('error') or payload.get('message') or payload}"
            )
        # 其他事件（如 usage / 中间帧）忽略


class DoubaoRealtimeClient:
    """单个「连接 + 会话」的轻量封装。"""

    def __init__(
        self,
        api_key: str,
        *,
        ws_url: str = DEFAULT_WS_URL,
        resource_id: str = DEFAULT_RESOURCE_ID,
        speaker: str = "saturn_zh_female_keainvsheng_tob",
        model_version: str = SC_MODEL_VERSION,
        bot_name: str = "小钰",
        system_role: str = "",
        speaking_style: str = "",
        strict_audit: bool = True,
        # keep_alive：麦克风静音时允许不上传音频而不报 52000042 空闲超时（推荐）
        input_mod: str = "keep_alive",
        sample_rate_in: int = 16000,
        sample_rate_out: int = 24000,
        audio_format_out: str = "pcm_s16le",
        connect_timeout: float = 15.0,
        session_timeout: float = 15.0,
    ) -> None:
        self.api_key = api_key
        self.ws_url = ws_url
        self.resource_id = resource_id
        self.speaker = speaker
        self.model_version = model_version
        self.bot_name = bot_name
        self.system_role = system_role
        self.speaking_style = speaking_style
        self.strict_audit = strict_audit
        self.input_mod = input_mod
        self.sample_rate_in = sample_rate_in
        self.sample_rate_out = sample_rate_out
        self.audio_format_out = audio_format_out
        self.connect_timeout = connect_timeout
        self.session_timeout = session_timeout

        self._ws = None
        self.session_id = ""
        self.dialog_id = ""
        self.logid = ""

    @property
    def connected(self) -> bool:
        return self._ws is not None

    def _headers(self) -> dict[str, str]:
        return {
            "X-Api-Key": self.api_key,
            "X-Api-Resource-Id": self.resource_id,
            "X-Api-Connect-Id": str(uuid.uuid4()),
        }

    def _session_config(self) -> dict[str, Any]:
        dialog: dict[str, Any] = {
            "extra": {
                "strict_audit": self.strict_audit,
                "input_mod": self.input_mod,
                "model": self.model_version,
            },
        }
        if self.model_version.startswith("2."):
            # SC2.0：人设只认 character_manifest（bot_name/system_role/speaking_style
            # 仅 O 版本生效，传了会被忽略——实测不传 manifest 时模型会自称内置角色）
            manifest_parts = [self.system_role or f"你是{self.bot_name}。"]
            if self.bot_name:
                manifest_parts.append(f"你的名字是{self.bot_name}。")
            if self.speaking_style:
                manifest_parts.append(f"说话风格：{self.speaking_style}")
            dialog["character_manifest"] = "\n".join(part for part in manifest_parts if part)
            if self.bot_name:
                dialog["bot_name"] = self.bot_name
        else:
            dialog["bot_name"] = self.bot_name
            if self.system_role:
                dialog["system_role"] = self.system_role
            if self.speaking_style:
                dialog["speaking_style"] = self.speaking_style
        if self.dialog_id:
            dialog["dialog_id"] = self.dialog_id
        return {
            "asr": {
                "audio_info": {
                    "format": "pcm",
                    "sample_rate": self.sample_rate_in,
                    "channel": 1,
                },
                "extra": {"end_smooth_window_ms": 800},
            },
            "tts": {
                "speaker": self.speaker,
                "audio_config": {
                    "channel": 1,
                    "format": self.audio_format_out,
                    "sample_rate": self.sample_rate_out,
                },
            },
            "dialog": dialog,
        }

    async def connect(self) -> None:
        if self._ws is not None:
            return
        try:
            self._ws = await websockets.connect(
                self.ws_url,
                additional_headers=self._headers(),
                max_size=20 * 1024 * 1024,
                open_timeout=self.connect_timeout,
                # 豆包网关不回 WS ping 帧：关闭库层心跳，靠 dialog.extra.input_mod=keep_alive
                # 与业务侧音频保活；否则长任务（Agent handoff）期间会被判 keepalive timeout
                ping_interval=None,
                ping_timeout=None,
            )
        except Exception as error:  # noqa: BLE001 - 统一转换为业务错误
            raise DoubaoRealtimeError(f"连接豆包实时语音失败: {error}") from error
        self.logid = self._ws.response.headers.get("x-tt-logid", "") if self._ws.response else ""
        await self._ws.send(encode_event(EVENT_START_CONNECTION, {}))
        await _wait_for_event(self._ws, EVENT_CONNECTION_STARTED, self.connect_timeout)

    async def start_session(self, dialog_id: str = "") -> str:
        if self._ws is None:
            await self.connect()
        self.session_id = str(uuid.uuid4())
        if dialog_id:
            self.dialog_id = dialog_id
        await self._ws.send(
            encode_event(EVENT_START_SESSION, self._session_config(), self.session_id)
        )
        frame = await _wait_for_event(self._ws, EVENT_SESSION_STARTED, self.session_timeout)
        payload = frame.get("payload") or {}
        self.dialog_id = str(payload.get("dialog_id") or "")
        return self.dialog_id

    async def send_audio(self, pcm16k: bytes) -> None:
        if self._ws is None or not self.session_id or not pcm16k:
            return
        await self._ws.send(encode_audio(pcm16k, self.session_id))

    async def send_text(self, text: str) -> None:
        if self._ws is None or not self.session_id:
            return
        await self._ws.send(
            encode_event(EVENT_CHAT_TEXT_QUERY, {"content": text}, self.session_id)
        )

    async def interrupt(self) -> None:
        if self._ws is None or not self.session_id:
            return
        await self._ws.send(encode_event(EVENT_CLIENT_INTERRUPT, {}, self.session_id))

    async def speak_text(self, text: str) -> None:
        """让模型把指定文本合成语音（ChatTTSText，事件 500）。

        用于「Agent 执行结果转语音」：S2S 模型本身不具备工具能力，
        任务型请求由 Agent 完成后把答案交给它播报。
        """
        if self._ws is None or not self.session_id or not text:
            return
        chunks = _split_for_tts(text)
        if not chunks:
            return
        first, rest = chunks[0], chunks[1:]
        await self._ws.send(
            encode_event(EVENT_CHAT_TTS_TEXT, {"start": True, "content": first, "end": not rest}, self.session_id)
        )
        for index, chunk in enumerate(rest):
            await self._ws.send(
                encode_event(
                    EVENT_CHAT_TTS_TEXT,
                    {"start": False, "content": chunk, "end": index == len(rest) - 1},
                    self.session_id,
                )
            )

    async def finish_session(self) -> None:
        if self._ws is None or not self.session_id:
            return
        try:
            await self._ws.send(encode_event(EVENT_FINISH_SESSION, {}, self.session_id))
        except Exception:  # noqa: BLE001 - 连接已断时忽略
            pass
        self.session_id = ""

    async def recv(self, timeout: float = 60.0) -> dict[str, Any] | None:
        """读取一帧。

        - 正常帧：解析后的字典
        - 空闲超时：返回 None（调用方可继续等待）
        - 连接关闭/读取失败：返回 ``{"type": "closed"}``
        """
        if self._ws is None:
            return {"type": "closed"}
        try:
            raw = await asyncio.wait_for(self._ws.recv(), timeout)
        except asyncio.TimeoutError:
            return None
        except Exception:  # noqa: BLE001 - 连接关闭/协议错误统一视为结束
            return {"type": "closed"}
        return decode_frame(raw)

    async def close(self) -> None:
        if self._ws is None:
            return
        try:
            await self._ws.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._ws = None
            self.session_id = ""


def resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """PCM16 单声道重采样。

    语音场景只需要「不刺耳、不失真」，采用分块线性插值；同采样率直接返回。
    奇数长度（半个采样点）会被截掉。
    """
    if not pcm or src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return pcm
    sample_count = len(pcm) // 2
    if sample_count <= 1:
        return pcm
    import struct

    samples = struct.unpack(f"<{sample_count}h", pcm[: sample_count * 2])
    ratio = dst_rate / float(src_rate)
    out_count = max(1, int(sample_count * ratio))
    out = [0] * out_count
    for index in range(out_count):
        src_pos = index / ratio
        left = int(src_pos)
        frac = src_pos - left
        right = min(left + 1, sample_count - 1)
        value = samples[left] * (1.0 - frac) + samples[right] * frac
        out[index] = int(max(-32768, min(32767, value)))
    return struct.pack(f"<{out_count}h", *out)
