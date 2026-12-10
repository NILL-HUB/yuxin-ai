"""语音工具：文本转语音 + 音频转文本。

复用平台 AudioService（SiliconFlow ASR/TTS）。Agent 可通过这两个工具
朗读回复或理解用户语音，返回 data URI / 纯文本，便于前端直接播放。
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field
from werkzeug.datastructures import FileStorage

from internal.service.audio_service import SUPPORTED_TTS_VOICES

logger = logging.getLogger(__name__)

# 单一权威：SiliconFlow 实际支持的音色（此前混入 OpenAI 名 alloy/nova 会 400）
_ALLOWED_VOICES = SUPPORTED_TTS_VOICES


def _load_audio_service():
    from internal.service.audio_service import AudioService
    from app.http.module import injector

    return injector.get(AudioService)


def _fetch_audio_bytes(url_or_b64: str) -> bytes:
    value = str(url_or_b64 or "").strip()
    if not value:
        raise ValueError("音频地址不能为空")
    if value.startswith("data:"):
        head, _, payload = value.partition(",")
        if ";base64" in head:
            return base64.b64decode(payload)
        import urllib.parse

        return urllib.parse.unquote_to_bytes(payload)
    if value.startswith("http://") or value.startswith("https://"):
        from internal.lib.http_client import fetch_bytes

        payload, _headers, _status = fetch_bytes(
            value, timeout_total=30, max_bytes=50 * 1024 * 1024
        )
        return payload
    # 兜底按 base64 解析
    return base64.b64decode(value)


class TtsSpeakInput(BaseModel):
    text: str = Field(..., description="要朗读的文本内容")
    voice: str = Field(
        default="alex",
        description="音色，可选 alloy/echo/fable/onyx/nova/shimmer/alex，默认 alex",
    )
    language: str = Field(
        default="",
        description="语言代码（如 zh/en），留空由服务端自动处理",
    )


def _tts_model_name(service: Any) -> str:
    """取 TTS 模型名（用于在模型池里定位计费资源行）。

    解析失败返回空串：计费侧会按「无匹配资源」跳过并记 info，
    **不能因为拿不到模型名就让语音合成失败**。
    """
    try:
        resolver = getattr(service, "_resolve_tts_model", None)
        if callable(resolver):
            return str(resolver() or "")
    except Exception:  # noqa: BLE001
        logger.debug("读取 TTS 模型名失败，计费将跳过", exc_info=True)
    return ""


def _asr_model_name(service: Any, provider: str, model: str) -> str:
    """取 ASR 模型名；调用方显式指定优先，其次服务端解析结果。"""
    if str(model or "").strip():
        return str(model).strip()
    try:
        resolver = getattr(service, "_resolve_asr_model", None)
        if callable(resolver):
            return str(resolver(provider, model) or "")
    except Exception:  # noqa: BLE001
        logger.debug("读取 ASR 模型名失败，计费将跳过", exc_info=True)
    return ""


def _charge_audio_usage(
    *,
    account_id: Any,
    model_type: str,
    model_name: str,
    quantity: int,
    unit: str,
    tool_name: str,
    message_id: str = "",
    description: str = "",
) -> None:
    """语音类工具按真实用量计费（TTS 按字符、ASR 按分钟/字符）。

    2026-12-03 全量核查：TTS/ASR 工具此前**完全没有计费**，也没接 `account_id`
    —— 模型池里 `doubao-seed-audio-1-5`（2 元/分钟）等价格从未生效。
    这里按实际用量落账，而不是按调用次数。

    计费失败不阻断交付（音频已生成/转写完成），只记 warning。
    """
    if not account_id or quantity <= 0:
        return
    try:
        from internal.extension.database_extension import db
        from internal.model.resource_pool_entity import ResourcePoolConfig
        from internal.service.resource_billing_service import charge_resource

        resource = (
            db.session.query(ResourcePoolConfig)
            .filter(
                ResourcePoolConfig.model_name == model_name,
                ResourcePoolConfig.model_type == model_type,
                ResourcePoolConfig.status == "active",
            )
            .order_by(ResourcePoolConfig.priority.desc())
            .first()
        )
        if resource is None:
            logger.info(
                "语音工具跳过计费：模型池无匹配资源 model=%s type=%s", model_name, model_type
            )
            return
        charge_resource(
            account_id,
            resource_id=str(resource.id),
            quantity=max(int(quantity), 1),
            unit=unit,
            source_type=model_type,
            feature_key=model_type,
            resource_kind=model_type,
            task_id=message_id,
            description=description or f"{model_type} 语音调用（{tool_name}）",
            tool_name=tool_name,
            provider=str(resource.provider or ""),
        )
    except Exception:  # noqa: BLE001 - 计费失败不影响已生成的音频
        logger.warning(
            "语音工具计费失败 tool=%s model=%s", tool_name, model_name, exc_info=True
        )


class TtsSpeakTool(BaseTool):
    name: str = "tts_speak"
    description: str = (
        "将文本合成为语音并返回音频 data URI（mp3），前端可直接播放。"
        "用于朗读回复、生成语音通知等场景。"
    )
    args_schema: type[BaseModel] = TtsSpeakInput

    # 计费上下文（由工厂注入，实例化期确定）
    account_id: str = ""
    message_id: str = ""

    def _run(self, text: str, voice: str = "alex", language: str = "", **kwargs: Any) -> str:
        normalized_text = str(text or "").strip()
        if not normalized_text:
            return json.dumps({"ok": False, "error": "文本不能为空"}, ensure_ascii=False)
        if voice not in _ALLOWED_VOICES:
            voice = "alex"
        try:
            service = _load_audio_service()
            response = service._create_tts_response(normalized_text, voice, language)
            chunks = []
            for chunk in response.iter_content(chunk_size=1024):
                if chunk:
                    chunks.append(chunk)
            audio_bytes = b"".join(chunks)
            if not audio_bytes:
                return json.dumps({"ok": False, "error": "TTS 未返回音频数据"}, ensure_ascii=False)
            data_uri = "data:audio/mpeg;base64," + base64.b64encode(audio_bytes).decode("ascii")
            # 成功出音频才计费（2026-12-03 补：此前 TTS 完全没计费，也没接 account_id）。
            # 计费与交付**必须隔离**：音频已经生成，扣费异常不能把结果变成 ok=false。
            try:
                _charge_audio_usage(
                    account_id=self.account_id,
                    model_type="tts",
                    model_name=_tts_model_name(service),
                    quantity=max(len(normalized_text), 1),
                    unit="char",
                    tool_name=self.name,
                    message_id=self.message_id,
                    description=f"语音合成：{len(normalized_text)} 字",
                )
            except Exception:  # noqa: BLE001 - 见上
                logger.warning("TTS 计费异常（不影响音频交付）", exc_info=True)
            payload: dict[str, Any] = {
                "ok": True,
                "audio_data_uri": data_uri,
                "voice": voice,
                "char_count": len(normalized_text),
                "message": "语音已生成，可直接播放或下载。",
            }
            # 产物回传约定：只给 base64 data URI 有两个问题——① 前端拿不到可保存的
            # 音频文件/附件卡；② data URI 很容易超过工具结果 60k 上限被截断，连模型
            # 都只拿到半截串（2026-12-04 产物链路审计发现，同族于 qrcode_generate）。
            # 落库失败只降级，不影响 data URI 交付。
            artifact = self._persist_audio(audio_bytes, voice=voice)
            if artifact:
                payload["artifacts"] = [artifact]
            return json.dumps(payload, ensure_ascii=False)
        except Exception as exc:
            logger.warning("TTS 工具调用失败", exc_info=True)
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    def _persist_audio(self, audio_bytes: bytes, *, voice: str = "") -> dict[str, Any] | None:
        """把合成音频落库成平台文件，返回 artifact；失败返回 None（不阻断交付）。"""
        account_id = str(self.account_id or "").strip()
        if not account_id or not audio_bytes:
            return None
        try:
            import uuid as _uuid

            from app.http.module import injector
            from internal.service.file_center_service import FileCenterService

            saved = injector.get(FileCenterService).save_generated_asset(
                account_id,
                filename=f"generated-audio_{_uuid.uuid4().hex}.mp3",
                content=audio_bytes,
                mime_type="audio/mpeg",
                folder="generated-audios",
                asset_folder="产物",
            )
            upload_file = saved.get("upload_file")
            artifact: dict[str, Any] = {
                "id": str(getattr(upload_file, "id", "") or ""),
                "name": str(getattr(upload_file, "name", "") or "音频.mp3"),
                "url": saved.get("url") or "",
                "mime_type": "audio/mpeg",
                "extension": "mp3",
            }
            if voice:
                artifact["voice"] = voice
            return artifact if artifact["url"] else None
        except Exception:  # noqa: BLE001 - 落库失败不影响 audio_data_uri 交付
            logger.warning("TTS 音频落库失败（降级为仅 data URI）", exc_info=True)
            return None

    async def _arun(self, text: str, voice: str = "alex", language: str = "", **kwargs: Any) -> str:
        return self._run(text=text, voice=voice, language=language, **kwargs)


class AudioTranscribeInput(BaseModel):
    audio_url: str = Field(
        ...,
        description="音频地址：http(s) URL 或 data:audio/...;base64,.... 格式",
    )
    language: str = Field(
        default="",
        description="音频语言代码（如 zh/en），留空由服务端自动检测",
    )
    provider: str = Field(
        default="",
        description="转写服务商，gpt_transcribe/gpt-transcribe 时切换增强模型，留空使用默认 ASR",
    )
    model: str = Field(
        default="",
        description="显式指定 ASR 模型名，留空按 provider 路由",
    )


class AudioTranscribeTool(BaseTool):
    name: str = "audio_transcribe"
    description: str = (
        "将语音音频转成文本。输入音频 URL 或 data URI，返回识别文本。"
        "用于理解用户语音留言、会议录音等场景。"
    )
    args_schema: type[BaseModel] = AudioTranscribeInput

    # 计费上下文（由工厂注入，实例化期确定）
    account_id: str = ""
    message_id: str = ""

    def _run(
        self,
        audio_url: str,
        language: str = "",
        provider: str = "",
        model: str = "",
        **kwargs: Any,
    ) -> str:
        try:
            audio_bytes = _fetch_audio_bytes(audio_url)
            if not audio_bytes:
                return json.dumps({"ok": False, "error": "音频内容为空"}, ensure_ascii=False)
            storage = FileStorage(
                stream=io.BytesIO(audio_bytes),
                filename="agent_audio.wav",
            )
            service = _load_audio_service()
            text = service.audio_to_text(
                storage,
                language=language,
                provider=provider,
                model=model,
            ).strip()
            # 转写成功才计费（2026-12-03 补：此前 ASR 完全没计费）。
            # ASR 的真实成本单位是「音频秒数」；这里没有解码时长，用
            # 识别出的文本长度做**保守下限**计量（1 字 ≈ 1 单位），
            # 宁可少收也不按未知时长多收；资源行 billing_unit 决定单价口径。
            try:
                _charge_audio_usage(
                    account_id=self.account_id,
                    model_type="asr",
                    model_name=_asr_model_name(service, provider, model),
                    quantity=max(len(text), 1),
                    unit="char",
                    tool_name=self.name,
                    message_id=self.message_id,
                    description=f"语音转写：识别 {len(text)} 字",
                )
            except Exception:  # noqa: BLE001 - 文本已产出，计费异常不得吞掉结果
                logger.warning("ASR 计费异常（不影响转写交付）", exc_info=True)
            return json.dumps({"ok": True, "text": text}, ensure_ascii=False)
        except Exception as exc:
            logger.warning("STT 工具调用失败", exc_info=True)
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    async def _arun(
        self,
        audio_url: str,
        language: str = "",
        provider: str = "",
        model: str = "",
        **kwargs: Any,
    ) -> str:
        return self._run(
            audio_url=audio_url,
            language=language,
            provider=provider,
            model=model,
            **kwargs,
        )


def _billing_context(kwargs: dict[str, Any]) -> dict[str, str]:
    """从工厂 kwargs 取计费上下文（实例化期注入，_run 的 inner 拿不到）。"""
    return {
        "account_id": str(kwargs.get("account_id") or kwargs.get("requester") or "").strip(),
        "message_id": str(kwargs.get("message_id") or kwargs.get("task_id") or "").strip(),
    }


def tts_speak(**kwargs: Any) -> BaseTool:
    return TtsSpeakTool(**_billing_context(kwargs))


def audio_transcribe(**kwargs: Any) -> BaseTool:
    return AudioTranscribeTool(**_billing_context(kwargs))
