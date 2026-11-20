"""Realtime voice session over Socket.IO.

客户端把 16kHz 单声道 PCM 音频持续推送到 ``/rt-voice`` 命名空间，
服务端在会话内做能量 VAD：检测到停顿后冻结当前语音段，转写为文本，
再调用辅助 Agent 的流式会话链路，并把答案按句合成 TTS 音频实时回传。

会话支持打断（barge-in）与停止：用户开口时客户端发 ``rt.barge``，
服务端取消当前 Agent 任务并停止 TTS；``rt.stop`` 则完全停止当前任务。
"""

import asyncio
import base64
import io
import json
import logging
import re
import struct
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from werkzeug.datastructures import FileStorage

from internal.core.agent.entities.queue_entity import QueueEvent


logger = logging.getLogger(__name__)

VOICE_NAMESPACE = "/rt-voice"

# 客户端上传的音频格式约定（前端 AudioContext 采集后降采样）
DEFAULT_SAMPLE_RATE = 16000
DEFAULT_CHANNELS = 1
DEFAULT_SAMPLE_WIDTH = 2  # Int16

# VAD 参数：能量阈值与停顿判定
_SPEECH_RMS_THRESHOLD = 620.0
_SILENCE_END_MS = 850
_MAX_UTTERANCE_SECONDS = 30.0

_STOP_WORDS = ("停止", "停一下", "停下", "stop", "quit", "cancel")
_PAUSE_WORDS = ("暂停", "pause")

# 端到端实时语音（豆包 S2S）下行音频参数：与豆包会话请求里的 tts.audio_config 保持一致
S2S_OUTPUT_SAMPLE_RATE = 24000
S2S_OUTPUT_FORMAT = "pcm_s16le"
S2S_INPUT_SAMPLE_RATE = 16000
# 豆包 dialog_id 的留存时长：2 小时内重新打开语音可延续上下文（服务端保留最近 20 轮）
_VOICE_DIALOG_TTL_SECONDS = 7200


def _rms_int16(pcm: bytes) -> float:
    if not pcm:
        return 0.0
    sample_count = len(pcm) // 2
    samples = struct.unpack(f"<{sample_count}h", pcm[: sample_count * 2])
    sum_squares = sum(sample * sample for sample in samples)
    return (sum_squares / sample_count) ** 0.5


def _pcm_to_wav_bytes(pcm: bytes, sample_rate: int, channels: int, sample_width: int) -> bytes:
    """把 Int16 PCM 包装为 WAV，供 ASR 接口直接使用。"""
    buffer = io.BytesIO()
    data_size = len(pcm)
    byte_rate = sample_rate * channels * sample_width
    block_align = channels * sample_width
    buffer.write(b"RIFF")
    buffer.write(struct.pack("<I", 36 + data_size))
    buffer.write(b"WAVE")
    buffer.write(b"fmt ")
    buffer.write(struct.pack("<I", 16))
    buffer.write(struct.pack("<HHIIHH", 1, channels, sample_rate, byte_rate, block_align, sample_width * 8))
    buffer.write(b"data")
    buffer.write(struct.pack("<I", data_size))
    buffer.write(pcm)
    return buffer.getvalue()


def _parse_sse_frame(frame: str) -> tuple[str, dict[str, Any]]:
    """解析辅助 Agent 流式 SSE 帧，返回 (event, data)。"""
    event = ""
    data_lines: list[str] = []
    for line in str(frame).splitlines():
        if not line:
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if not data_lines:
        return event, {}
    try:
        return event, json.loads("\n".join(data_lines))
    except (TypeError, ValueError):
        return event, {"answer": "\n".join(data_lines)}


def _is_control_command(text: str, words: tuple[str, ...]) -> bool:
    normalized = re.sub(r"[\s，。,．!?！？]+", "", str(text or "").lower())
    return any(word.lower() in normalized for word in words)


def _resolve_session_services():
    from app.http.module import injector
    from internal.service.assistant_agent_service import AssistantAgentService
    from internal.service.audio_service import AudioService

    return injector.get(AudioService), injector.get(AssistantAgentService)


@dataclass
class RealtimeVoiceSession:
    """单个 Socket 的实时语音会话状态。"""

    sid: str
    account_id: UUID
    sample_rate: int = DEFAULT_SAMPLE_RATE
    channels: int = DEFAULT_CHANNELS
    sample_width: int = DEFAULT_SAMPLE_WIDTH
    buffer: bytearray = field(default_factory=bytearray)
    pending_turn: bytes = b""
    lock: threading.Lock = field(default_factory=threading.Lock)
    turn_task: asyncio.Task | None = None
    drain_task: asyncio.Task | None = None
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    current_turn_id: str = ""
    current_message_id: str = ""
    paused: bool = False
    cancelled: bool = False
    # 端到端实时语音（豆包 S2S）会话：惰性建立；pipeline 模式保持为 None
    s2s_client: Any = None
    s2s_task: asyncio.Task | None = None
    s2s_ready: bool = False
    s2s_speaking: bool = False
    # 建连/重连退避时间点（time.monotonic）：失败后 5s 内不再尝试，避免每帧都重连
    s2s_retry_at: float = 0.0
    # S2S 模式下任务型请求转交 Agent：执行中标志 + 任务句柄 + 复用的会话 ID
    agent_busy: bool = False
    agent_task: asyncio.Task | None = None
    agent_conversation_id: str = ""
    # 最近一次 ASR 文本：以 ASREnded(459) 为「用户说完」的权威信号触发意图判定
    s2s_last_asr_text: str = ""
    # 语音链路模式："" 未解析 / "pipeline" / "doubao_s2s"
    mode: str = ""
    _speech_active: bool = False
    _speech_seen: bool = False
    _last_voice_at: float = 0.0
    _last_silence_at: float = 0.0
    _turn_seq: int = 0

    def reset(self, sample_rate: int | None = None) -> None:
        with self.lock:
            self.buffer.clear()
            self._speech_active = False
            self._speech_seen = False
            self._last_voice_at = 0.0
            self._last_silence_at = 0.0
            if sample_rate:
                self.sample_rate = int(sample_rate)

    def append_audio(self, chunk: bytes) -> tuple[bool, bytes]:
        """追加音频并更新 VAD。

        返回 (是否结束本段语音, 冻结的语音字节)。语音段结束后立即冻结，
        避免新一轮音频混入本轮转写。
        """
        if not chunk:
            return False, b""
        with self.lock:
            if self.paused or self.cancelled:
                return False, b""
            self.buffer.extend(chunk)
            now = time.monotonic()
            rms = _rms_int16(bytes(chunk))
            if rms >= _SPEECH_RMS_THRESHOLD:
                self._speech_active = True
                self._speech_seen = True
                self._last_voice_at = now
                self._last_silence_at = now
                return False, b""
            if not self._speech_active:
                # 语音未开始或上一段已冻结：静音不触发新一轮转写
                if len(self.buffer) > self.sample_rate * self.channels * self.sample_width * 10:
                    self.buffer.clear()
                return False, b""
            self._last_silence_at = now
            silence_ms = (now - self._last_voice_at) * 1000.0
            if silence_ms < _SILENCE_END_MS:
                return False, b""
            max_seconds = self.sample_rate * self.channels * self.sample_width * _MAX_UTTERANCE_SECONDS
            if len(self.buffer) >= max_seconds:
                if self._speech_seen:
                    return True, self._freeze_locked()
                self.buffer.clear()
                self._speech_seen = False
                return False, b""
            if self._speech_seen:
                return True, self._freeze_locked()
            self.buffer.clear()
            self._speech_seen = False
            return False, b""

    def take_utterance(self) -> bytes:
        """冻结当前语音段，供转写线程使用。"""
        with self.lock:
            return self._freeze_locked()

    def _freeze_locked(self) -> bytes:
        """调用方必须已持有 lock。"""
        data = bytes(self.buffer)
        self.buffer.clear()
        self._speech_active = False
        self._speech_seen = False
        self._last_voice_at = 0.0
        self._last_silence_at = 0.0
        return data

    def pending_bytes(self) -> int:
        with self.lock:
            return len(self.buffer)

    def pending_turn_ready(self) -> tuple[bool, bytes]:
        with self.lock:
            if self.pending_turn:
                utterance, self.pending_turn = self.pending_turn, b""
                return True, utterance
            return False, b""

    def cancel(self) -> None:
        with self.lock:
            self.cancelled = True

    def resume(self) -> None:
        with self.lock:
            self.cancelled = False


class RealtimeVoiceService:
    """管理实时语音会话，并把音频转写/Agent 流/TTS 编排成 Socket 事件。

    两条链路：
    - ``pipeline``（默认）：能量 VAD → ASR → Agent → 逐句 TTS（SiliconFlow）。
    - ``doubao_s2s``：豆包端到端实时语音（全双工），音频直通、模型自动 VAD/打断，
      由 admin「全局控制配置 → realtime_voice」开启并配置音色/人设。
    """

    # 语音链路配置的进程内短缓存（每个音频帧读 DB 不现实；admin 更新 15s 内生效）
    _VOICE_CONFIG_TTL = 15.0
    _voice_config_cache: dict[str, Any] = {"value": None, "at": 0.0}

    def __init__(self) -> None:
        self._sessions: dict[str, RealtimeVoiceSession] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    @classmethod
    def load_realtime_voice_config(cls) -> dict[str, Any]:
        """读取 admin 配置并解密语音 API Key（带短缓存）。"""
        now = time.monotonic()
        cached = cls._voice_config_cache.get("value")
        cached_at = float(cls._voice_config_cache.get("at") or 0.0)
        if cached is not None and (now - cached_at) < cls._VOICE_CONFIG_TTL:
            return cached

        config: dict[str, Any] = {
            "enabled": False,
            "provider": "pipeline",
            "api_key": "",
            "resource_id": "volc.speech.dialog",
            "speaker": "saturn_zh_female_keainvsheng_tob",
            "model_version": "2.2.0.0",
            "bot_name": "小钰",
            "system_role": "",
            "speaking_style": "",
            "strict_audit": True,
        }
        try:
            from internal.service.global_control_config_service import GlobalControlConfigService

            raw = GlobalControlConfigService().get_config("realtime_voice")
            config.update({
                "enabled": bool(raw.get("enabled")),
                "provider": str(raw.get("provider") or "pipeline"),
                "resource_id": str(raw.get("resource_id") or "volc.speech.dialog"),
                "speaker": str(raw.get("speaker") or config["speaker"]),
                "model_version": str(raw.get("model_version") or config["model_version"]),
                "bot_name": str(raw.get("bot_name") or "小钰"),
                "system_role": str(raw.get("system_role") or ""),
                "speaking_style": str(raw.get("speaking_style") or ""),
                "strict_audit": bool(raw.get("strict_audit")),
            })
            encrypted = str(raw.get("api_key_encrypted") or "")
            if encrypted:
                from internal.service.tool_credential_encryptor import decrypt_value

                config["api_key"] = decrypt_value(encrypted)
        except Exception:  # noqa: BLE001 - 配置缺失时回退 pipeline，不影响语音坞可用
            logger.warning("[rt-voice] load realtime_voice config failed", exc_info=True)

        cls._voice_config_cache["value"] = config
        cls._voice_config_cache["at"] = now
        return config

    @classmethod
    def invalidate_config_cache(cls) -> None:
        cls._voice_config_cache["value"] = None
        cls._voice_config_cache["at"] = 0.0

    def create_session(self, sid: str, account_id: UUID) -> RealtimeVoiceSession:
        session = RealtimeVoiceSession(sid=sid, account_id=account_id)
        with self._lock:
            existing = self._sessions.get(sid)
            if existing:
                existing.cancel()
                existing.turn_task = None
                client = existing.s2s_client
                existing.s2s_client = None
                existing.s2s_ready = False
                if existing.s2s_task is not None:
                    existing.s2s_task.cancel()
                    existing.s2s_task = None
                if client is not None:
                    try:
                        loop = asyncio.get_running_loop()
                    except RuntimeError:
                        loop = None
                    if loop is not None:
                        loop.create_task(client.close())
            self._sessions[sid] = session
        return session

    def get_session(self, sid: str) -> RealtimeVoiceSession | None:
        with self._lock:
            return self._sessions.get(sid)

    def remove_session(self, sid: str) -> None:
        session = None
        with self._lock:
            session = self._sessions.pop(sid, None)
        if session:
            session.cancel()
            client = session.s2s_client
            session.s2s_client = None
            session.s2s_ready = False
            task = session.s2s_task
            session.s2s_task = None
            if task is not None:
                task.cancel()
            if client is not None:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = None
                if loop is not None:
                    loop.create_task(client.close())

    async def handle_audio(self, sid: str, chunk: bytes) -> None:
        """处理客户端上传的音频帧；语音段结束后启动转写任务。"""
        session = self.get_session(sid)
        if not session or not chunk:
            return
        mode = await self._resolve_mode(session)
        if mode == "doubao_s2s":
            await self._handle_audio_s2s(session, chunk)
            return
        turn_ready, utterance = session.append_audio(chunk)
        if turn_ready and utterance:
            if session.turn_task is None:
                await self._start_turn(session, utterance)
            else:
                # 上一轮仍在处理：挂起本轮，结束后再启动
                session.pending_turn = utterance

    # ------------------------------------------------------------------
    # 端到端实时语音（豆包 S2S）
    # ------------------------------------------------------------------
    async def _resolve_mode(self, session: RealtimeVoiceSession) -> str:
        """解析会话使用的语音链路（每会话只解析一次）。"""
        if session.mode:
            return session.mode
        config = await asyncio.to_thread(self.load_realtime_voice_config)
        use_s2s = (
            bool(config.get("enabled"))
            and str(config.get("provider") or "") == "doubao_s2s"
            and bool(config.get("api_key"))
        )
        session.mode = "doubao_s2s" if use_s2s else "pipeline"
        return session.mode

    @classmethod
    def _load_voice_dialog_id(cls, account_id) -> str:
        """读取账号上次的豆包 dialog_id（跨连接延续上下文）。"""
        client = cls._voice_redis()
        if client is None or not account_id:
            return ""
        try:
            value = client.get(f"voice:dialog:{account_id}")
            return value.decode("utf-8") if isinstance(value, bytes) else str(value or "")
        except Exception:  # noqa: BLE001 - Redis 不可用时不阻塞建连
            logger.debug("[rt-voice] load dialog_id failed", exc_info=True)
            return ""

    @classmethod
    @classmethod
    def _save_voice_dialog_id(cls, account_id, dialog_id: str) -> None:
        client = cls._voice_redis()
        if client is None or not account_id or not dialog_id:
            return
        try:
            client.setex(f"voice:dialog:{account_id}", _VOICE_DIALOG_TTL_SECONDS, str(dialog_id))
        except Exception:  # noqa: BLE001
            logger.debug("[rt-voice] save dialog_id failed", exc_info=True)

    @staticmethod
    def _voice_redis():
        try:
            from app.http.module import injector
            from redis import Redis

            return injector.get(Redis)
        except Exception:  # noqa: BLE001
            return None

    async def _ensure_s2s(self, session: RealtimeVoiceSession) -> bool:
        """惰性建立豆包连接与会话（失败后 5s 内不重试，避免逐帧重连风暴）。"""
        if session.s2s_ready and session.s2s_client is not None:
            return True
        now = time.monotonic()
        if now < float(session.s2s_retry_at or 0.0):
            return False
        config = await asyncio.to_thread(self.load_realtime_voice_config)
        if not (config.get("enabled") and config.get("api_key")):
            return False
        from internal.service.doubao_realtime_client import DoubaoRealtimeClient

        client = DoubaoRealtimeClient(
            config["api_key"],
            resource_id=str(config.get("resource_id") or "volc.speech.dialog"),
            speaker=str(config.get("speaker") or "saturn_zh_female_keainvsheng_tob"),
            model_version=str(config.get("model_version") or "2.2.0.0"),
            bot_name=str(config.get("bot_name") or "小钰"),
            system_role=str(config.get("system_role") or ""),
            speaking_style=str(config.get("speaking_style") or ""),
            strict_audit=bool(config.get("strict_audit", True)),
            input_mod="keep_alive",
            sample_rate_in=S2S_INPUT_SAMPLE_RATE,
            sample_rate_out=S2S_OUTPUT_SAMPLE_RATE,
            audio_format_out=S2S_OUTPUT_FORMAT,
        )
        try:
            await client.connect()
            # 跨连接延续：豆包按 dialog_id 保留最近 20 轮上下文；断线重连/重新打开语音坞
            # 时带上上次的 dialog_id，小钰能接着刚才的话题聊（Redis 2 小时过期）。
            cached_dialog_id = await asyncio.to_thread(
                self._load_voice_dialog_id, session.account_id
            )
            dialog_id = await client.start_session(dialog_id=cached_dialog_id)
            if dialog_id:
                await asyncio.to_thread(
                    self._save_voice_dialog_id, session.account_id, dialog_id
                )
        except Exception as error:  # noqa: BLE001
            logger.warning("[rt-voice] s2s connect failed: %s", error)
            session.s2s_retry_at = time.monotonic() + 5.0
            await client.close()
            await self._emit(session, "rt.error", {"message": f"实时语音连接失败：{error}"})
            return False
        session.s2s_client = client
        session.s2s_ready = True
        session.s2s_task = asyncio.create_task(self._s2s_recv_loop(session, client))
        logger.info("[rt-voice] s2s session started sid=%s dialog=%s", session.sid, client.dialog_id)
        return True

    async def _handle_audio_s2s(self, session: RealtimeVoiceSession, chunk: bytes) -> None:
        if session.paused or session.cancelled:
            return
        if not await self._ensure_s2s(session):
            return
        from internal.service.doubao_realtime_client import resample_pcm16

        pcm = chunk
        if int(session.sample_rate or 0) != S2S_INPUT_SAMPLE_RATE:
            pcm = resample_pcm16(chunk, int(session.sample_rate), S2S_INPUT_SAMPLE_RATE)
        try:
            await session.s2s_client.send_audio(pcm)
        except Exception as error:  # noqa: BLE001
            logger.warning("[rt-voice] s2s send audio failed: %s", error)
            await self._close_s2s(session)

    async def _s2s_recv_loop(self, session: RealtimeVoiceSession, client) -> None:
        try:
            while session.s2s_client is client and not session.cancelled:
                frame = await client.recv(timeout=90.0)
                if frame is None:
                    continue
                if frame.get("type") == "closed":
                    break
                await self._handle_s2s_frame(session, frame)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            logger.warning("[rt-voice] s2s recv loop error sid=%s", session.sid, exc_info=True)
        finally:
            if session.s2s_client is client:
                session.s2s_ready = False
                session.s2s_speaking = False

    async def _handle_s2s_frame(self, session: RealtimeVoiceSession, frame: dict[str, Any]) -> None:
        from internal.service import doubao_realtime_protocol as protocol

        if frame.get("type") == protocol.MSG_ERROR:
            await self._handle_s2s_error(
                session,
                str(frame.get("error_message") or ""),
                frame.get("error_code"),
            )
            return
        event = frame.get("event")
        payload = frame.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}

        if event == protocol.EVENT_ASR_INFO:
            # 用户开口：立即让前端停止播报（全双工打断）。
            # 已暂停/已停止时忽略：暂停后环境噪声仍可能触发 ASRInfo，
            # 若照发 listening 会把用户的「暂停」立刻覆盖掉。
            if session.paused:
                return
            session.s2s_speaking = False
            await self._emit(session, "rt.barge-in", {})
            await self._emit(session, "rt.state", {"state": "listening"})
        elif event == protocol.EVENT_ASR_RESPONSE:
            text, final = protocol.extract_asr_text(frame)
            if text:
                session.s2s_last_asr_text = text
                await self._emit(session, "rt.transcript", {"text": text, "final": final})
        elif event == protocol.EVENT_ASR_ENDED:
            # 459 表示「模型认为用户说完」：此时用累积的 ASR 文本做意图判定，
            # 而不是依赖 451 的 is_interim（服务端可能整段都标为中间结果）。
            # 文本**不清零**：459 与 451 的到达顺序不保证，下一轮 451 会覆盖；
            # 清空会让「459 先到」的场景永远拿不到文本、任务型请求漏进闲聊链路。
            await self._emit(session, "rt.state", {"state": "thinking"})
            transcript = str(session.s2s_last_asr_text or "").strip()
            logger.info("[rt-voice] asr ended transcript=%s", transcript[:60])
            if transcript:
                await self._maybe_handoff_to_agent(session, transcript)
        elif event == protocol.EVENT_CHAT_RESPONSE:
            delta = str(payload.get("content") or "")
            if delta:
                await self._emit(session, "rt.agent", {"delta": delta, "source": "s2s"})
        elif event == protocol.EVENT_TTS_SENTENCE_START:
            session.s2s_speaking = True
            await self._emit(session, "rt.state", {"state": "speaking"})
        elif event == protocol.EVENT_TTS_RESPONSE:
            audio = frame.get("payload") or b""
            if isinstance(audio, (bytes, bytearray)) and audio:
                await self._emit(session, "rt.pcm", {
                    "audio": base64.b64encode(bytes(audio)).decode("ascii"),
                    "sample_rate": S2S_OUTPUT_SAMPLE_RATE,
                    "format": S2S_OUTPUT_FORMAT,
                })
        elif event == protocol.EVENT_TTS_ENDED:
            session.s2s_speaking = False
            exit_intent = str(payload.get("status_code") or "") == protocol.STATUS_USER_EXIT
            await self._emit(session, "rt.state", {"state": "listening"})
            await self._emit(session, "rt.turn-complete", {"user_exit": exit_intent})
        elif event == protocol.EVENT_USAGE_RESPONSE:
            logger.info("[rt-voice] s2s usage sid=%s %s", session.sid, json.dumps(payload, ensure_ascii=False))
            # 用量留痕（cost=0：豆包按 token 后付费，统一计价尚未接入；数量与模型可审计）
            await asyncio.to_thread(self._record_voice_usage, session.account_id, payload)
        elif event in (
            protocol.EVENT_SESSION_FAILED,
            protocol.EVENT_DIALOG_COMMON_ERROR,
        ):
            await self._handle_s2s_error(
                session,
                str(payload.get("message") or payload.get("error") or "语音服务异常"),
                payload.get("status_code"),
            )

    # 可静默重连的错误特征：音频空闲超时 / 客户端数据不足 —— 由下一帧音频触发重连，
    # 不弹错（前端只会看到回到 listening）。真正的鉴权/参数错误才提示用户。
    _S2S_RECONNECT_HINTS = ("IdleTimeout", "LackData", "idle", "timeout", "Timeout")

    async def _maybe_handoff_to_agent(self, session: RealtimeVoiceSession, text: str) -> None:
        """S2S 不具备工具能力：任务型请求转交 Agent，结果交回 S2S 播报。"""
        if session.agent_busy or session.s2s_client is None:
            return
        from internal.service.voice_intent_router import INTENT_TASK, VoiceIntentRouter

        if VoiceIntentRouter.classify(text) != INTENT_TASK:
            return
        session.agent_busy = True
        # 先让前端停止正在播放的闲聊音频，并打断模型即将输出的闲聊回复
        await self._emit(session, "rt.barge-in", {})
        try:
            await session.s2s_client.interrupt()
        except Exception:  # noqa: BLE001
            logger.warning("[rt-voice] s2s interrupt on handoff failed", exc_info=True)
        await self._emit(session, "rt.state", {"state": "thinking", "text": text})
        logger.warning("[rt-voice] handoff to agent sid=%s query=%s", session.sid, text[:80])
        session.agent_task = asyncio.create_task(self._run_agent_for_voice(session, text))

    async def _run_agent_for_voice(self, session: RealtimeVoiceSession, transcript: str) -> None:
        """在线程里跑 Agent（同步生成器），完成后用 ChatTTSText 让豆包播报。"""
        try:
            _, assistant_service = await asyncio.to_thread(_resolve_session_services)
            answer, conversation_id = await asyncio.to_thread(
                self._collect_agent_answer,
                assistant_service,
                session,
                transcript,
            )
            if conversation_id:
                session.agent_conversation_id = conversation_id
            if not answer:
                await self._emit(session, "rt.state", {"state": "listening"})
                return
            client = session.s2s_client
            if client is None:
                return
            await client.speak_text(answer)
        except asyncio.CancelledError:
            pass
        except Exception as error:  # noqa: BLE001
            logger.exception("[rt-voice] agent handoff failed: %s", error)
            await self._emit(session, "rt.error", {"message": "语音任务执行失败，请稍后再试"})
        finally:
            session.agent_busy = False

    @staticmethod
    def _collect_agent_answer(assistant_service, session: RealtimeVoiceSession, transcript: str) -> tuple[str, str]:
        """同步执行 Agent 流并收集完整答案（不在此处做 TTS）。"""
        from internal.lib.runtime_context import app_session_scope
        from internal.model import Account

        with app_session_scope():
            try:
                account = assistant_service.db.session.query(Account).filter_by(id=session.account_id).first()
            except Exception:
                account = None
            if account is None:
                return "", ""
            req = SimpleNamespace(
                query=SimpleNamespace(data=transcript),
                conversation_id=SimpleNamespace(data=session.agent_conversation_id or ""),
                image_urls=SimpleNamespace(data=[]),
                reasoning_effort=SimpleNamespace(data=""),
            )
            parts: list[str] = []
            conversation_id = ""
            try:
                generator = assistant_service.chat(req, account)
                for frame in generator:
                    if session.cancelled:
                        break
                    event, data = _parse_sse_frame(frame)
                    if event == QueueEvent.AGENT_MESSAGE.value:
                        chunk = str(data.get("answer") or "")
                        if chunk:
                            parts.append(chunk)
                            session.queue.put_nowait({
                                "event": "rt.agent",
                                "data": {"delta": chunk, "source": "agent"},
                            })
                    elif event == QueueEvent.AGENT_END.value:
                        conversation_id = str(data.get("conversation_id") or "")
                        break
                    elif event == "error":
                        # 余额不足/任务失败等：把错误话术也交给语音播报，避免用户只听到沉默
                        message = str(data.get("message") or data.get("error") or "")
                        if message and not parts:
                            parts.append(message)
                        break
            except Exception:
                logger.exception("[rt-voice] agent stream failed during voice handoff")
            return "".join(parts).strip(), conversation_id

    async def _handle_s2s_error(
        self,
        session: RealtimeVoiceSession,
        message: str,
        code: Any = None,
    ) -> None:
        if any(hint in message for hint in self._S2S_RECONNECT_HINTS):
            logger.info("[rt-voice] s2s session recycled (%s): %s", code, message)
            await self._close_s2s(session)
            session.s2s_retry_at = time.monotonic() + 1.0
            # 已暂停（用户点了暂停/停止）时不要把状态改回 listening——否则前端
            # 「暂停」立刻被覆盖成「正在聆听」，用户以为按钮没生效
            if not session.paused:
                await self._emit(session, "rt.state", {"state": "listening"})
            return
        await self._emit(session, "rt.error", {
            "message": f"语音服务错误 {code or ''}: {message}".strip(),
        })

    @staticmethod
    def build_voice_usage_row(account_id, usage: dict[str, Any]) -> dict[str, Any]:
        """把豆包 UsageResponse 的 usage 归一为计量事件字段（纯函数，便于测试）。"""
        def _int(key: str) -> int:
            try:
                return max(0, int((usage or {}).get(key) or 0))
            except (TypeError, ValueError):
                return 0

        input_tokens = _int("input_text_tokens") + _int("input_audio_tokens")
        output_tokens = _int("output_text_tokens") + _int("output_audio_tokens")
        cached_tokens = _int("cached_text_tokens") + _int("cached_audio_tokens")
        return {
            "task_id": f"voice:{account_id}",
            "model_id": "doubao-realtime",
            "source_type": "voice_s2s",
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_input_tokens": cached_tokens,
            "billing_basis": "voice_token",
            "unit": "token",
            "quantity": input_tokens + output_tokens + cached_tokens,
            "is_estimated": False,
            "estimated_credits": 0,
            "actual_credits": 0,
            "cost_credits": 0,
            "account_id": account_id,
            "resource_kind": "voice",
            "tool_name": "",
        }

    @staticmethod
    def _record_voice_usage(account_id, payload: dict[str, Any]) -> None:
        """异步热路径外落库：语音轮次 token 用量写入 billing_usage_event（失败不影响会话）。"""
        usage = (payload or {}).get("usage") if isinstance(payload, dict) else None
        if not isinstance(usage, dict):
            return
        try:
            from internal.lib.runtime_context import app_session_scope
            from internal.extension.database_extension import db
            from internal.model.billing import BillingUsageEvent

            row = RealtimeVoiceService.build_voice_usage_row(account_id, usage)
            with app_session_scope():
                db.session.add(BillingUsageEvent(**row))
                db.session.commit()
        except Exception:  # noqa: BLE001 - 计量留痕失败不打断语音
            logger.warning("[rt-voice] 语音用量落库失败", exc_info=True)

    async def _close_s2s(self, session: RealtimeVoiceSession) -> None:
        client = session.s2s_client
        session.s2s_client = None
        session.s2s_ready = False
        session.s2s_speaking = False
        task = session.s2s_task
        session.s2s_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        self._cancel_agent_task(session)
        if client is not None:
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _cancel_agent_task(session: RealtimeVoiceSession) -> None:
        task = session.agent_task
        session.agent_task = None
        session.agent_busy = False
        if task is not None and not task.done():
            task.cancel()

    async def _start_turn(self, session: RealtimeVoiceSession, utterance: bytes | None = None) -> None:
        if utterance is None:
            utterance = session.take_utterance()
        if not utterance or len(utterance) < 512:
            return
        if _rms_int16(utterance) < 400:
            # 无有效语音能量（背景噪声/静音），不进入转写
            return
        if session.turn_task is not None:
            return
        session._turn_seq += 1
        session.current_turn_id = str(session._turn_seq)
        turn_id = session.current_turn_id
        session.cancelled = False
        await session.queue.put({
            "event": "rt.state",
            "data": {"turn_id": turn_id, "state": "transcribing", "text": ""},
        })

        async def _run() -> None:
            try:
                await self._process_turn(session, turn_id, utterance)
            except asyncio.CancelledError:
                pass
            except Exception as error:
                logger.exception("realtime voice turn failed: %s", error)
                await self._emit(session, "rt.error", {"message": "语音会话处理失败"})
            finally:
                session.turn_task = None
                ready, queued = session.pending_turn_ready()
                if ready and _rms_int16(queued) >= 400:
                    await self._start_turn(session, queued)
                    return
                if not session.paused:
                    await self._emit(session, "rt.state", {"turn_id": turn_id, "state": "listening"})

        session.turn_task = asyncio.create_task(_run())

    async def _process_turn(self, session: RealtimeVoiceSession, turn_id: str, utterance: bytes) -> None:
        audio_service, assistant_service = await asyncio.to_thread(_resolve_session_services)

        transcript = await asyncio.to_thread(
            self._transcribe,
            audio_service,
            session,
            utterance,
        )
        transcript = str(transcript or "").strip()
        if not transcript:
            return

        await session.queue.put({
            "event": "rt.transcript",
            "data": {"turn_id": turn_id, "text": transcript, "final": True},
        })

        if session.cancelled:
            return
        if _is_control_command(transcript, _STOP_WORDS) or _is_control_command(transcript, _PAUSE_WORDS):
            self._stop_active_task(session, assistant_service)
            await session.queue.put({
                "event": "rt.control",
                "data": {"turn_id": turn_id, "action": "stop", "text": transcript},
            })
            session.paused = True
            await asyncio.sleep(1.2)
            session.paused = False
            session.resume()
            await self._emit(session, "rt.state", {"turn_id": turn_id, "state": "listening"})
            return

        await session.queue.put({
            "event": "rt.state",
            "data": {"turn_id": turn_id, "state": "thinking", "text": transcript},
        })
        await asyncio.to_thread(
            self._run_agent_turn,
            assistant_service,
            audio_service,
            session,
            transcript,
            turn_id,
        )

    @staticmethod
    def _transcribe(audio_service, session: RealtimeVoiceSession, utterance: bytes) -> str:
        wav_bytes = _pcm_to_wav_bytes(
            utterance,
            session.sample_rate,
            session.channels,
            session.sample_width,
        )
        storage = FileStorage(
            stream=io.BytesIO(wav_bytes),
            filename="realtime-voice.wav",
        )
        return audio_service.audio_to_text(storage, language="zh")

    @staticmethod
    def _stop_active_task(session: RealtimeVoiceSession, assistant_service) -> None:
        from internal.lib.runtime_context import session_scope
        from internal.model import Account

        task_id = session.current_message_id
        if not task_id:
            session.cancel()
            return
        # session_scope：本方法在事件循环线程内同步执行 DB 访问，
        # 退出时归还 session，避免该线程的事务长期悬空。
        with session_scope():
            try:
                account = assistant_service.db.session.query(Account).filter_by(id=session.account_id).first()
            except Exception:
                account = None
            if account is not None:
                try:
                    assistant_service.stop_chat(UUID(task_id), account, service=assistant_service)
                except Exception as error:
                    logger.warning("realtime voice stop_chat failed: %s", error)
        session.cancel()

    @staticmethod
    def _run_agent_turn(
        assistant_service,
        audio_service,
        session: RealtimeVoiceSession,
        transcript: str,
        turn_id: str,
    ) -> None:
        from internal.lib.runtime_context import app_session_scope
        from internal.model import Account

        # app_session_scope 同时负责「进入 app 上下文」与「退出归还 session」，
        # 替代原先手写的 flask_app.app_context() + finally remove 组合。
        with app_session_scope():
            try:
                account = assistant_service.db.session.query(Account).filter_by(id=session.account_id).first()
            except Exception:
                account = None
            if account is None:
                return

            req = SimpleNamespace(
                query=SimpleNamespace(data=transcript),
                conversation_id=SimpleNamespace(data=""),
                image_urls=SimpleNamespace(data=[]),
                reasoning_effort=SimpleNamespace(data=""),
            )
            try:
                generator = assistant_service.chat(req, account)
                RealtimeVoiceService._speak_agent_stream(generator, audio_service, session, turn_id)
            except Exception as error:
                logger.exception("realtime voice agent turn failed: %s", error)
                session.queue.put_nowait({
                    "event": "rt.error",
                    "data": {"turn_id": turn_id, "message": "Agent 执行失败"},
                })

    @staticmethod
    def _speak_agent_stream(
        generator,
        audio_service,
        session: RealtimeVoiceSession,
        turn_id: str,
    ) -> None:
        answer_parts: list[str] = []
        message_id = ""
        conversation_id = ""

        for frame in generator:
            if session.cancelled:
                break
            event, data = _parse_sse_frame(frame)
            session.queue.put_nowait({
                "event": "rt.stream",
                "data": {
                    "turn_id": turn_id,
                    "event": event,
                    "data": data,
                },
            })
            if event == QueueEvent.AGENT_MESSAGE.value:
                if not message_id:
                    message_id = str(data.get("message_id") or data.get("id") or "")
                    if message_id:
                        session.current_message_id = message_id
                answer_chunk = str(data.get("answer") or data.get("thought") or "")
                if answer_chunk:
                    answer_parts.append(answer_chunk)
                    session.queue.put_nowait({
                        "event": "rt.agent",
                        "data": {"turn_id": turn_id, "delta": answer_chunk},
                    })
            elif event == QueueEvent.AGENT_END.value:
                message_id = str(data.get("message_id") or data.get("id") or "")
                conversation_id = str(data.get("conversation_id") or "")
                if message_id:
                    session.current_message_id = message_id
                break
            elif event == "error":
                session.queue.put_nowait({
                    "event": "rt.error",
                    "data": {"turn_id": turn_id, "message": "Agent 返回错误"},
                })
                break

        if session.cancelled:
            return

        answer = "".join(answer_parts).strip()
        if not answer:
            return

        sentences = audio_service.split_sentences(answer)
        if not sentences:
            sentences = [answer]
        session.queue.put_nowait({
            "event": "rt.state",
            "data": {"turn_id": turn_id, "state": "speaking", "text": answer},
        })
        for index, sentence in enumerate(sentences):
            if session.cancelled:
                break
            try:
                response = audio_service._create_tts_response(sentence, "alex", language="zh")
            except Exception as error:
                logger.warning("realtime voice TTS failed for sentence: %s", error)
                continue
            try:
                chunks: list[bytes] = []
                for chunk in response.iter_content(chunk_size=1024):
                    if chunk:
                        chunks.append(chunk)
                audio = base64.b64encode(b"".join(chunks)).decode("ascii")
                session.queue.put_nowait({
                    "event": "rt.audio",
                    "data": {
                        "turn_id": turn_id,
                        "message_id": message_id,
                        "conversation_id": conversation_id,
                        "sentence_index": index,
                        "sentence_count": len(sentences),
                        "sentence": sentence,
                        "audio": audio,
                        "final": index == len(sentences) - 1,
                    },
                })
            finally:
                response.close()

        session.queue.put_nowait({
            "event": "rt.state",
            "data": {"turn_id": turn_id, "state": "listening", "text": answer},
        })
        session.queue.put_nowait({
            "event": "rt.turn-complete",
            "data": {"turn_id": turn_id},
        })

    async def _emit(self, session: RealtimeVoiceSession, event: str, data: dict[str, Any]) -> None:
        await session.queue.put({"event": event, "data": data})

    async def handle_barge(self, sid: str) -> None:
        """用户开口打断：取消当前 Agent 任务与 TTS，立即回到聆听态。"""
        session = self.get_session(sid)
        if not session:
            return
        if session.s2s_client is not None:
            # 全双工链路：模型自身会判停；本地只需打断兜底 + 回到聆听态
            await session.s2s_client.interrupt()
            self._cancel_agent_task(session)
            session.s2s_speaking = False
            await self._emit(session, "rt.state", {"turn_id": session.current_turn_id, "state": "listening"})
            return
        session.cancel()
        if session.turn_task is not None:
            session.turn_task.cancel()
            session.turn_task = None
        _, assistant_service = await asyncio.to_thread(_resolve_session_services)
        await asyncio.to_thread(self._stop_active_task, session, assistant_service)
        session.paused = False
        session.resume()
        await self._emit(session, "rt.state", {"turn_id": session.current_turn_id, "state": "listening"})

    async def handle_pause(self, sid: str) -> None:
        session = self.get_session(sid)
        if not session:
            return
        if session.s2s_client is not None:
            await session.s2s_client.interrupt()
            session.paused = True
            await self._emit(session, "rt.state", {"turn_id": session.current_turn_id, "state": "paused"})
            return
        session.cancel()
        if session.turn_task is not None:
            session.turn_task.cancel()
            session.turn_task = None
        session.paused = True
        await self._emit(session, "rt.state", {"turn_id": session.current_turn_id, "state": "paused"})

    async def handle_stop(self, sid: str) -> None:
        """完全停止当前任务并暂停会话，等待用户再次恢复。"""
        session = self.get_session(sid)
        if not session:
            return
        if session.s2s_client is not None:
            try:
                await session.s2s_client.interrupt()
                await session.s2s_client.finish_session()
            except Exception:  # noqa: BLE001
                logger.warning("[rt-voice] s2s stop failed", exc_info=True)
            self._cancel_agent_task(session)
            session.paused = True
            await self._emit(session, "rt.state", {"turn_id": session.current_turn_id, "state": "paused"})
            return
        session.cancel()
        if session.turn_task is not None:
            session.turn_task.cancel()
            session.turn_task = None
        _, assistant_service = await asyncio.to_thread(_resolve_session_services)
        await asyncio.to_thread(self._stop_active_task, session, assistant_service)
        session.paused = True
        await self._emit(session, "rt.state", {"turn_id": session.current_turn_id, "state": "paused"})

    async def handle_resume(self, sid: str) -> None:
        session = self.get_session(sid)
        if not session:
            return
        session.paused = False
        session.resume()
        await self._emit(session, "rt.state", {"turn_id": session.current_turn_id, "state": "listening"})
