"""多模态记忆：图片 → 文本描述（只记描述，不建多模态向量库）。

设计取舍
--------
记忆的检索、embedding、衰减、冲突消解全部建立在**文本**之上。为了不引入
CLIP 一类多模态向量库与第二套索引，图片只做「一次视觉理解 → 文本 caption」，
caption 随记忆正文一起 embedding。命中记忆后原图 URL 从 metadata 取回展示。

成本与降级
----------
- 每轮最多处理 ``MAX_IMAGES`` 张；
- 单张失败（下载/模型/超时）只跳过该图，不影响其余记忆写入；
- 未配置视觉模型时返回空 caption，记忆正文退化为「用户发送了 N 张图片」。
"""

from __future__ import annotations

import io
import logging
from typing import Any

logger = logging.getLogger(__name__)

MAX_IMAGES = 3
MAX_CAPTION_CHARS = 1200

# 音频：优先 ASR 转写（成本远低于视觉理解），不建多模态向量库。
# 与图片共用「每轮最多 3 个媒体」预算；单条失败/超限只跳过该条。
MAX_AUDIO_ITEMS = 3
MAX_AUDIO_BYTES = 20 * 1024 * 1024
MAX_TRANSCRIPT_CHARS = 300

# 视频：抽音轨 ASR + 抽 3 帧视觉描述，不做全片理解（成本与时长双限制）
MAX_VIDEO_ITEMS = 2
MAX_VIDEO_BYTES = 50 * 1024 * 1024
MAX_VIDEO_SECONDS = 60
MAX_VIDEO_FRAMES = 3

VIDEO_FRAME_PROMPT = (
    "用 1 句话描述这一帧画面（主体、场景、可辨认的文字），"
    "用于用户长期记忆检索；不要臆测画面里没有的信息。"
)

_AUDIO_EXT_BY_MIME = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/ogg": "ogg",
    "audio/webm": "webm",
    "audio/amr": "amr",
}

# 图片：用户要求「既然不能存图片本身，就把图片内容完整用文字描绘出来」。
# 只写 1-2 句摘要会让细节永久丢失，追问时模型只能编——所以这里要求详尽。
CAPTION_PROMPT = (
    "请用中文**完整详细**描绘这张图片，按以下维度分段输出：\n"
    "1. 主体：有谁/有什么、数量、外观、动作、表情；\n"
    "2. 环境：场景、地点线索、时间/天气/光线；\n"
    "3. 文字：画面中所有可辨认的文字（原样抄录，包括标牌、字幕、水印）；\n"
    "4. 构图与细节：视角、前景/背景、颜色、材质、值得注意的物品与位置关系；\n"
    "5. 若为截图：界面名称、可见的按钮/菜单/字段与数值。\n"
    "只描述画面中真实存在的内容，不要臆测；不确定的地方写「无法辨认」。"
)

AUDIO_SUMMARY_PROMPT = (
    "下面是一段语音的完整转写。请提取用户真正关心的核心要点，"
    "用中文分条列出（每条一句话，最多 6 条），保留具体的人名/时间/数字/决定；"
    "不要复述寒暄，不要编造转写里没有的信息。\n\n转写：\n{text}"
)

VIDEO_SUMMARY_PROMPT = (
    "下面是一段视频的时间轴（每段含起止秒数、画面描述与语音转写）。"
    "请用中文提炼整体内容：3-6 条要点，保留关键人物/地点/时间/事件顺序；"
    "不要编造时间轴里没有的信息。\n\n时间轴：\n{timeline}"
)


class MediaCaptionService:
    """把图片转成简短文本描述（同步，供 Celery 记忆写入任务调用）。"""

    def captions(
        self, image_urls: list[str] | None, *, keep_placeholders: bool = False
    ) -> list[str]:
        """图片 → 完整描述。``keep_placeholders`` 时与输入等长（失败空串），
        供写入端按下标配对 URL，避免 zip 把后续描述错挂到前一张图。"""
        urls = [str(url or "").strip() for url in (image_urls or [])]
        urls = [url for url in urls if url][:MAX_IMAGES]
        if not urls:
            return []

        # 延迟导入：避免记忆写入模块在无视觉依赖时加载工具链
        from internal.core.tools.builtin_tools.providers.vision_tools.vision_analyze import (
            _resolve_image_data_uri,
        )
        from internal.core.vision.vision_invoke import invoke_vision_model

        results: list[str] = []
        for url in urls:
            try:
                data_uri = _resolve_image_data_uri(url)
                text = str(invoke_vision_model(data_uri, CAPTION_PROMPT) or "").strip()
                text = " ".join(text.split())[:MAX_CAPTION_CHARS]
                if text:
                    results.append(text)
                elif keep_placeholders:
                    results.append("")
            except Exception:
                logger.warning(
                    "图片记忆 caption 失败（跳过该图）url=%s", url[:120], exc_info=True
                )
                if keep_placeholders:
                    results.append("")
        return results

    def transcribe(self, audio_urls: list[str] | None) -> list[str]:
        """音频 → 文本转写（ASR 优先；失败只跳过该条，不阻断记忆写入）。

        为什么不「描述音频」：音频里最有价值的是**说了什么**，ASR 转写比让
        视觉/omni 模型概述更准也更便宜（ASR 单价远低于 LLM）。
        """
        urls = [str(url or "").strip() for url in (audio_urls or [])]
        urls = [url for url in urls if url][:MAX_AUDIO_ITEMS]
        if not urls:
            return []

        from app.http.module import injector
        from internal.service.audio_service import AudioService

        results: list[str] = []
        service = injector.get(AudioService)
        for url in urls:
            try:
                raw, mime = self._download_audio(url)
                from werkzeug.datastructures import FileStorage

                filename = "voice.%s" % _AUDIO_EXT_BY_MIME.get(mime, "mp3")
                text = str(
                    service.audio_to_text(
                        FileStorage(
                            stream=io.BytesIO(raw),
                            filename=filename,
                            content_type=mime or "audio/mpeg",
                        )
                    )
                    or ""
                ).strip()
                text = " ".join(text.split())[:MAX_TRANSCRIPT_CHARS]
                if text:
                    results.append(text)
            except Exception:
                logger.warning(
                    "音频记忆转写失败（跳过该段）url=%s", url[:120], exc_info=True
                )
        return results

    @staticmethod
    def _download_audio(url: str) -> tuple[bytes, str]:
        """下载音频并做 URL 安全校验与大小上限（与图片同源守卫）。"""
        return MediaCaptionService._download_media(url, MAX_AUDIO_BYTES)

    @staticmethod
    def _download_media(url: str, max_bytes: int) -> tuple[bytes, str]:
        """下载媒体（音频/视频）并做 URL 安全校验与大小上限。"""
        from internal.core.tools.builtin_tools.providers.vision_tools.vision_analyze import (
            _is_safe_image_url,
        )
        from internal.lib.http_client import fetch_bytes

        safe, reason = _is_safe_image_url(url)
        if not safe:
            raise ValueError(reason)
        raw, headers, _status = fetch_bytes(
            url, timeout_total=60, max_bytes=max_bytes + 1
        )
        if len(raw) > max_bytes:
            raise ValueError("媒体文件超过大小限制")
        mime = ""
        for key, value in (headers or {}).items():
            if str(key).lower() == "content-type":
                mime = str(value)
                break
        return raw, (mime or "application/octet-stream").split(";")[0].strip()

    def describe_videos(self, video_urls: list[str] | None) -> list[str]:
        """视频 → 文本：抽音轨 ASR + 抽帧视觉描述（不做全片理解）。

        为什么不做全片：逐秒理解成本过高（历史实测单任务百万 token）；
        记忆只需要「这段视频讲了什么/画面里有什么」这一层信息。
        """
        urls = [str(url or "").strip() for url in (video_urls or [])]
        urls = [url for url in urls if url][:MAX_VIDEO_ITEMS]
        if not urls:
            return []

        results: list[str] = []
        for url in urls:
            try:
                text = self._describe_one_video(url)
                if text:
                    results.append(text)
            except Exception:
                logger.warning(
                    "视频记忆描述失败（跳过该段）url=%s", url[:120], exc_info=True
                )
        return results

    def _describe_one_video(self, url: str) -> str:
        import base64
        import os
        import tempfile
        from pathlib import Path

        from internal.core.vision.vision_invoke import (
            extract_video_audio,
            extract_video_frames_with_offsets,
            invoke_vision_model,
            probe_duration_sec,
        )
        from werkzeug.datastructures import FileStorage

        raw, mime = self._download_media(url, MAX_VIDEO_BYTES)
        suffix = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm"}.get(
            mime, ".mp4"
        )
        parts: list[str] = []
        with tempfile.TemporaryDirectory(prefix="mem_video_") as tmp:
            video_path = os.path.join(tmp, "input" + suffix)
            Path(video_path).write_bytes(raw)

            duration = 0.0
            try:
                duration = float(probe_duration_sec(video_path) or 0.0)
            except Exception:
                duration = 0.0
            if duration > MAX_VIDEO_SECONDS:
                return f"用户发送了 1 段约 {int(duration)} 秒的视频（超出 {MAX_VIDEO_SECONDS} 秒处理上限，仅记录时长）"

            # 1) 音轨 → ASR
            try:
                wav_path = os.path.join(tmp, "audio.wav")
                extract_video_audio(video_path, wav_path)
                from app.http.module import injector
                from internal.service.audio_service import AudioService

                with open(wav_path, "rb") as fp:
                    text = str(
                        injector.get(AudioService).audio_to_text(
                            FileStorage(stream=fp, filename="video.wav", content_type="audio/wav")
                        )
                        or ""
                    ).strip()
                text = " ".join(text.split())[:MAX_TRANSCRIPT_CHARS]
                if text:
                    parts.append("语音：" + text)
            except Exception:
                logger.info("视频无音轨或音轨转写失败（继续抽帧）url=%s", url[:120])

            # 2) 抽帧 → 视觉描述
            try:
                frames = extract_video_frames_with_offsets(
                    video_path, os.path.join(tmp, "frames"), MAX_VIDEO_FRAMES
                )
                caps: list[str] = []
                for frame in frames[:MAX_VIDEO_FRAMES]:
                    data = Path(frame.path).read_bytes()
                    data_uri = (
                        "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
                    )
                    caption = str(
                        invoke_vision_model(data_uri, VIDEO_FRAME_PROMPT) or ""
                    ).strip()
                    caption = " ".join(caption.split())[:MAX_CAPTION_CHARS]
                    if caption:
                        caps.append(caption)
                if caps:
                    parts.append("画面：" + "；".join(caps))
            except Exception:
                logger.info("视频抽帧描述失败（保留音轨信息）url=%s", url[:120], exc_info=True)

        return "；".join(parts)

    @staticmethod
    def _memory_llm():
        from internal.service.language_model_service import LanguageModelService

        return LanguageModelService.get_feature_model("memory_consolidation")

    @classmethod
    def summarize_with_llm(
        cls, text: str, prompt_template: str, max_chars: int = 800
    ) -> str:
        """用记忆巩固模型提炼要点（失败返回空串，调用方降级为截断原文）。"""
        content = str(text or "").strip()
        if not content:
            return ""
        try:
            llm = cls._memory_llm()
            if llm is None:
                return ""
            template = str(prompt_template).replace("{timeline}", "{text}")
            answer = str(
                llm.invoke(template.format(text=content[:6000])).content or ""
            ).strip()
            return " ".join(answer.split())[:max_chars]
        except Exception:
            logger.warning("媒体要点提炼失败（降级为截断原文）", exc_info=True)
            return ""

    def transcribe_with_segments(self, audio_urls: list[str] | None) -> list[dict]:
        """音频：全文转写 + 带时间戳分段（摘要与「某分钟讲了什么」都基于它）。"""
        urls = [str(url or "").strip() for url in (audio_urls or [])]
        urls = [url for url in urls if url][:MAX_AUDIO_ITEMS]
        if not urls:
            return []

        from werkzeug.datastructures import FileStorage

        from app.http.module import injector
        from internal.service.audio_service import AudioService

        service = injector.get(AudioService)
        results: list[dict] = []
        for url in urls:
            try:
                raw, mime = self._download_audio(url)
                filename = "voice.%s" % _AUDIO_EXT_BY_MIME.get(mime, "mp3")
                text, cues = service.audio_to_text_with_segments(
                    FileStorage(
                        stream=io.BytesIO(raw),
                        filename=filename,
                        content_type=mime or "audio/mpeg",
                    )
                )
                segments = [
                    {
                        "start": round(float(cue["start"]), 2),
                        "end": round(float(cue["end"]), 2),
                        "transcript": str(cue["text"]),
                    }
                    for cue in (cues or [])
                ]
                results.append(
                    {
                        "url": url,
                        "transcript": str(text or "").strip(),
                        "segments": segments,
                        "duration": segments[-1]["end"] if segments else 0.0,
                    }
                )
            except Exception:
                logger.warning(
                    "音频记忆转写失败（跳过该段）url=%s", url[:120], exc_info=True
                )
        return results

    def describe_videos_detailed(self, video_urls: list[str] | None) -> list[dict]:
        """视频：抽音轨 ASR + 每 10 秒一帧描述 → 时间轴 + 整体摘要。"""
        urls = [str(url or "").strip() for url in (video_urls or [])]
        urls = [url for url in urls if url][:MAX_VIDEO_ITEMS]
        if not urls:
            return []

        results: list[dict] = []
        for url in urls:
            try:
                results.append(self._describe_video_asset(url))
            except Exception:
                logger.warning(
                    "视频记忆描述失败（跳过该段）url=%s", url[:120], exc_info=True
                )
        return results

    def _describe_video_asset(self, url: str) -> dict:
        import base64
        import os
        import tempfile
        from pathlib import Path

        from werkzeug.datastructures import FileStorage

        from internal.core.vision.vision_invoke import (
            extract_video_audio,
            extract_video_frames_with_offsets,
            invoke_vision_model,
            probe_duration_sec,
        )

        raw, mime = self._download_media(url, MAX_VIDEO_BYTES)
        suffix = {
            "video/mp4": ".mp4",
            "video/quicktime": ".mov",
            "video/webm": ".webm",
        }.get(mime, ".mp4")

        transcript = ""
        segments: list[dict] = []
        frame_items: list[dict] = []
        duration = 0.0

        with tempfile.TemporaryDirectory(prefix="mem_video_") as tmp:
            video_path = os.path.join(tmp, "input" + suffix)
            Path(video_path).write_bytes(raw)

            try:
                duration = float(probe_duration_sec(video_path) or 0.0)
            except Exception:
                duration = 0.0
            if duration > MAX_VIDEO_SECONDS:
                return {
                    "url": url,
                    "duration": duration,
                    "summary": (
                        f"用户发送了 1 段约 {int(duration)} 秒的视频"
                        f"（超出 {MAX_VIDEO_SECONDS} 秒处理上限，仅记录时长）"
                    ),
                    "transcript": "",
                    "timeline": [],
                }

            # 1) 音轨 → 全文转写 + 分段
            try:
                wav_path = os.path.join(tmp, "audio.wav")
                extract_video_audio(video_path, wav_path)
                from app.http.module import injector
                from internal.service.audio_service import AudioService

                with open(wav_path, "rb") as fp:
                    text, cues = injector.get(AudioService).audio_to_text_with_segments(
                        FileStorage(stream=fp, filename="video.wav", content_type="audio/wav")
                    )
                transcript = str(text or "").strip()
                segments = [
                    {
                        "start": round(float(cue["start"]), 2),
                        "end": round(float(cue["end"]), 2),
                        "transcript": str(cue["text"]),
                    }
                    for cue in (cues or [])
                ]
            except Exception:
                logger.info("视频无音轨或音轨转写失败（继续抽帧）url=%s", url[:120])

            # 2) 每 10 秒抽一帧并描述（最多 12 帧）
            window = 10.0
            frame_count = max(1, min(12, int((duration + window - 1) // window) if duration else 6))
            try:
                frames = extract_video_frames_with_offsets(
                    video_path, os.path.join(tmp, "frames"), frame_count
                )
                for frame in frames:
                    data = Path(frame.path).read_bytes()
                    data_uri = (
                        "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
                    )
                    caption = str(
                        invoke_vision_model(data_uri, VIDEO_FRAME_PROMPT) or ""
                    ).strip()
                    caption = " ".join(caption.split())[:MAX_CAPTION_CHARS]
                    if caption:
                        frame_items.append(
                            {
                                "start": float(frame.time_offset or 0.0),
                                "caption": caption,
                            }
                        )
            except Exception:
                logger.info("视频抽帧描述失败（保留音轨信息）url=%s", url[:120], exc_info=True)

        timeline = self._build_timeline(duration, frame_items, segments, window)
        timeline_text = "\n".join(
            f"[{int(item['start'])}-{int(item['end'])}s] "
            f"{item.get('caption') or ''} {item.get('transcript') or ''}".strip()
            for item in timeline
        )
        summary = self.summarize_with_llm(
            timeline_text, VIDEO_SUMMARY_PROMPT, max_chars=800
        )
        if not summary:
            summary = timeline_text[:600]

        detail_text = timeline_text[:4000]
        return {
            "url": url,
            "duration": duration,
            "summary": summary,
            "transcript": transcript,
            "timeline": timeline,
            "detail_text": detail_text,
        }

    @staticmethod
    def _build_timeline(
        duration: float,
        frame_items: list[dict],
        segments: list[dict],
        window: float,
    ) -> list[dict]:
        """把帧描述与 ASR 分段按固定时间窗合并成时间轴（缺失就留空，不编造）。"""
        total = max(duration or 0.0, *(item["end"] for item in segments)) if segments else duration
        if not total:
            total = max((f["start"] for f in frame_items), default=0.0) + window
        count = max(1, min(12, int((total + window - 1) // window)))
        timeline = []
        for index in range(count):
            start = index * window
            end = min(total, (index + 1) * window)
            window_frames = [
                f for f in frame_items if start <= f["start"] < max(end, start + window)
            ]
            window_segments = [
                s for s in segments if s["start"] < end and s["end"] > start
            ]
            caption = "；".join(f["caption"] for f in window_frames[:2])
            transcript = " ".join(s["transcript"] for s in window_segments).strip()
            if caption or transcript:
                timeline.append(
                    {
                        "start": round(start, 2),
                        "end": round(end, 2),
                        "caption": caption,
                        "transcript": transcript,
                    }
                )
        return timeline

    @staticmethod
    def build_content(
        query: str,
        ai_response: str,
        captions: list[str],
        image_count: int,
        transcripts: list[str] | None = None,
        video_descriptions: list[str] | None = None,
    ) -> str:
        """把图片/语音/视频描述拼进记忆正文（保持 User/Assistant 结构便于抽取）。"""
        media_parts: list[str] = []
        if captions:
            media_parts.append("[图片] " + "；".join(captions))
        elif image_count > 0:
            media_parts.append(f"[图片] 用户发送了 {image_count} 张图片（未能生成描述）")
        if transcripts:
            media_parts.append("[语音] " + "；".join(transcripts))
        for description in video_descriptions or []:
            text = str(description or "").strip()
            if text:
                media_parts.append("[视频] " + text)
        media = ("\n" + "\n".join(media_parts)) if media_parts else ""
        return f"User: {query}{media}\nAssistant: {ai_response}"

    @staticmethod
    def as_metadata(image_urls: list[str] | None, captions: list[str]) -> dict[str, Any]:
        return {
            "image_urls": list(image_urls or []),
            "image_captions": list(captions),
        }
