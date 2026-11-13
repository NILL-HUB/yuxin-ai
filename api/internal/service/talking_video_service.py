"""口播视频服务：用户视频素材 + 文稿 → TTS → 百炼视频口型驱动 → 字幕/BGM → 成品库。

链路（2026-10-20 实机打通）：
1. 文稿按句切段（每段 ≤ ``_MAX_SEGMENT_CHARS`` 字，约 4–5 秒语音）；
2. 每段 TTS（audio_service：CosyVoice2 / MOSS）→ mp3，ffprobe 取时长；
3. 每段 ``bl video ref --ref-video <用户视频URL> --video-voice <段音频>
   --duration 5 --watermark false --async``（并发提交）→ 轮询 → 下载；
4. 每段视频裁到对应音频时长（口型与音轨严格对齐）→ 拼接视频 + 拼接音频；
5. ASS 字幕（按段精确时间轴，复用 ffmpeg_finish.render_ass）+ 可选 BGM 混音 +
   应用层「AI 生成」标识（默认开启，符合深度合成标识要求）；
6. 转码压缩 → 成品库（复用 BailianVideoService.store_video）→ 返回可播放直链。

为什么分段：百炼口播单次时长有限（实测 5 秒档），长文稿必须分段生成后拼接；按段生成
同时让字幕时间轴精确（不需要 ASR 强制对齐）。分段不增加按秒计费总额。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from injector import inject

from internal.core.video.ffmpeg_edit import _escape_subtitle_path
from internal.core.video.ffmpeg_finish import render_ass
from internal.exception import FailException, ValidateErrorException
from internal.extension.database_extension import db
from internal.service.audio_service import AudioService
from internal.service.bailian_video_service import BailianVideoService
from internal.service.file_center_service import FileCenterService
from internal.service.workai_service import (
    DEFAULT_VOICE as _WORKAI_DEFAULT_VOICE,
    SYSTEM_VOICES as _WORKAI_SYSTEM_VOICES,
    WorkAIService,
    LIPSYNC_TIMEOUT_SECONDS as _WORKAI_LIPSYNC_TIMEOUT,
    TTS_TIMEOUT_SECONDS as _WORKAI_TTS_TIMEOUT,
)

logger = logging.getLogger(__name__)

_MAX_SEGMENT_CHARS = 18
_SEGMENT_SECONDS = 5
_MAX_SEGMENTS = 40
_MAX_SCRIPT_CHARS = 800
_SUBMIT_CONCURRENCY = 4
_POLL_INTERVAL_SECONDS = 15
_POLL_TIMEOUT_SECONDS = 1800
_ASPECTS = {"9:16", "16:9", "1:1", "4:3", "3:4"}
_RESOLUTIONS = {"720P", "1080P"}
_VIDEO_EXTS = {"mp4", "mov", "webm", "mkv", "avi"}
_AI_LABEL_TEXT = "AI 生成"


@dataclass
class TalkingVideoResult:
    """口播视频生成结果。"""

    ok: bool
    url: str = ""
    name: str = ""
    document_id: str = ""
    knowledge_base_id: str = ""
    duration_sec: float = 0.0
    segments: int = 0
    provider: str = ""
    error: str = ""
    # 成品附件（store_video 返回的 artifact）——任务用它把成片回填到对话消息
    artifact: dict[str, Any] = field(default_factory=dict)


@inject
@dataclass
class TalkingVideoService:
    """口播视频编排服务（TTS + 百炼口型驱动 + ffmpeg 合成 + 成品库）。"""

    audio_service: AudioService = field(default=None)
    file_center_service: FileCenterService = field(default=None)
    bailian_service: BailianVideoService = field(default=None)
    workai_service: WorkAIService = field(default=None)

    # ------------------------------------------------------------------ #
    #  主流程
    # ------------------------------------------------------------------ #
    def generate(
        self,
        account: Any,
        *,
        script: str,
        source_entry_id: str,
        voice: str = "",
        provider: str = "auto",
        aspect: str = "9:16",
        resolution: str = "720P",
        bgm_entry_id: str = "",
        with_subtitles: bool = True,
        ai_label: bool = True,
        name: str = "",
    ) -> TalkingVideoResult:
        """用用户视频素材 + 文稿生成口播视频（同步阻塞；由 Celery 任务调用）。

        provider：
        - `auto`（默认）：已配置小狐狸时走小狐狸，否则走百炼；
        - `workai`：小狐狸 TTS + 单次对口型（画面跟随素材，不改比例/分辨率）；
        - `bailian`：百炼分段口型驱动（可控制画面比例/分辨率）。
        """
        normalized_script = str(script or "").strip()
        if not normalized_script:
            raise ValidateErrorException("缺少口播文稿（script）")
        if len(normalized_script) > _MAX_SCRIPT_CHARS:
            raise ValidateErrorException(
                f"文稿过长（{len(normalized_script)} 字），请控制在 {_MAX_SCRIPT_CHARS} 字以内"
            )
        normalized_aspect = str(aspect or "9:16").strip()
        if normalized_aspect not in _ASPECTS:
            raise ValidateErrorException(f"不支持的画面比例：{normalized_aspect}")
        normalized_resolution = str(resolution or "720P").strip().upper()
        if normalized_resolution not in _RESOLUTIONS:
            raise ValidateErrorException(f"不支持的分辨率：{normalized_resolution}")

        provider_name = self._resolve_provider(provider)
        source = self._resolve_media(account, source_entry_id, expect_exts=_VIDEO_EXTS)
        bgm_url = ""
        if str(bgm_entry_id or "").strip():
            bgm_url = self._resolve_media(account, bgm_entry_id).get("url") or ""

        # 素材解析已拿到 URL；长耗时 TTS/对口型/ffmpeg 期间不得持有 DB 事务，
        # 否则结算时 account 行锁等待会触发 statement timeout（2026-11-13 实测）。
        try:
            db.session.rollback()
        except Exception:
            logger.warning("口播视频生成前释放只读事务失败", exc_info=True)

        workdir = Path(tempfile.mkdtemp(prefix="talking-video-"))
        try:
            if provider_name == "workai":
                return self._generate_workai(
                    account=account,
                    script=normalized_script,
                    source=source,
                    voice=voice,
                    bgm_url=bgm_url,
                    with_subtitles=bool(with_subtitles),
                    ai_label=bool(ai_label),
                    name=name,
                    workdir=workdir,
                )
            return self._generate_bailian(
                account=account,
                script=normalized_script,
                source=source,
                voice=voice,
                aspect=normalized_aspect,
                resolution=normalized_resolution,
                bgm_url=bgm_url,
                with_subtitles=bool(with_subtitles),
                ai_label=bool(ai_label),
                name=name,
                workdir=workdir,
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _resolve_provider(self, provider: str) -> str:
        """解析口播通道；`auto` 按凭证可用性选择（小狐狸优先）。"""
        name = str(provider or "auto").strip().lower()
        if name not in {"auto", "workai", "bailian"}:
            raise ValidateErrorException(f"不支持的口播通道：{name}")
        if name != "auto":
            return name
        if self.workai_service is not None and self.workai_service.is_configured():
            return "workai"
        if self.bailian_service is not None and self.bailian_service._resolve_api_key():
            return "bailian"
        raise FailException(
            "未配置口播视频凭证：请在管理后台配置小狐狸 WORKAI_API_KEY 或百炼 DASHSCOPE_API_KEY"
        )

    @staticmethod
    def _prepare_lipsync_video(url: str) -> tuple[str, str]:
        """返回小狐狸可直接拉取的视频直链：`(url, 临时公开对象 key)`。

        预签名 URL 带 `?q-signature=...` 等 query，小狐狸创建任务时会判为无效
        （errno=1「创建任务失败」）。带 query 的地址一律转成临时公有读副本；
        无 query 的地址（已公开的直链）原样返回，不产生副本。
        """
        link = str(url or "").strip()
        parsed = urlparse(link)
        if not link or not parsed.query:
            return link, ""
        key = unquote(parsed.path.lstrip("/"))
        if not key:
            raise FailException("视频素材地址无效，无法生成小狐狸可访问直链")
        from internal.service.cos_service import CosService

        return CosService.create_public_temp_copy(key)

    def _generate_bailian(
        self,
        *,
        account: Any,
        script: str,
        source: dict[str, Any],
        voice: str,
        aspect: str,
        resolution: str,
        bgm_url: str,
        with_subtitles: bool,
        ai_label: bool,
        name: str,
        workdir: Path,
    ) -> TalkingVideoResult:
        """百炼通道：分段 TTS + 分段口型 + 精确拼接（原链路，行为不变）。"""
        segments = self._split_script(script)
        if not segments:
            raise ValidateErrorException("文稿切分后为空，请补充内容")
        if len(segments) > _MAX_SEGMENTS:
            raise ValidateErrorException(
                f"文稿切分后共 {len(segments)} 段，超过上限 {_MAX_SEGMENTS} 段；请精简文稿"
            )

        audio_info: list[dict[str, Any]] = []
        for index, text in enumerate(segments):
            audio_path = workdir / f"seg_{index:02d}.mp3"
            audio_path.write_bytes(self._tts_bytes(text, voice or "alex"))
            duration = self._probe_duration(audio_path)
            if duration <= 0:
                raise FailException(f"第 {index + 1} 段语音时长为 0，请重试")
            audio_info.append(
                {"text": text, "path": audio_path, "duration": duration}
            )

        task_ids = self._submit_segments(
            source["url"], audio_info, aspect, resolution
        )
        self._wait_tasks(task_ids)

        trimmed: list[Path] = []
        for index, info in enumerate(audio_info):
            raw_path = workdir / f"raw_{index:02d}.mp4"
            self._download_segment(task_ids[index], raw_path)
            trimmed_path = workdir / f"trim_{index:02d}.mp4"
            self._trim_segment(raw_path, trimmed_path, info["duration"])
            trimmed.append(trimmed_path)

        video_only = workdir / "video_only.mp4"
        audio_only = workdir / "audio_only.m4a"
        self._concat_videos(trimmed, video_only)
        self._concat_audio([info["path"] for info in audio_info], audio_only)

        width, height = self._probe_display(video_only)
        cues = self._build_cues(audio_info)
        ass_path = workdir / "subtitles.ass"
        ass_path.write_text(
            render_ass(cues, width=width, height=height), encoding="utf-8"
        )

        final_path = workdir / "talking_final.mp4"
        self._compose_final(
            video_only=video_only,
            audio_only=audio_only,
            ass_path=ass_path,
            output=final_path,
            with_subtitles=with_subtitles,
            ai_label=ai_label,
            width=width,
            height=height,
            bgm_url=bgm_url,
        )

        return self._store_result(
            account=account,
            final_path=final_path,
            name=name,
            segments=len(segments),
            provider="bailian",
        )

    def _generate_workai(
        self,
        *,
        account: Any,
        script: str,
        source: dict[str, Any],
        voice: str,
        bgm_url: str,
        with_subtitles: bool,
        ai_label: bool,
        name: str,
        workdir: Path,
    ) -> TalkingVideoResult:
        """小狐狸通道：整段 TTS + 单次对口型，再叠加字幕/BGM/AI 标识。"""
        if self.workai_service is None:
            raise FailException("小狐狸服务未初始化")

        voice_id = self._resolve_workai_voice(voice)
        tts_task = self.workai_service.submit_tts(script, voice_id)
        tts = self.workai_service.wait_task(
            "tts", tts_task, timeout=_WORKAI_TTS_TIMEOUT
        )
        audio_url = str(tts.get("audio_url") or "").strip()
        if not audio_url:
            raise FailException("小狐狸语音合成未返回音频地址")

        audio_path = workdir / "voice.mp3"
        self.workai_service.download(audio_url, audio_path)
        duration = self._probe_duration(audio_path)
        if duration <= 0:
            raise FailException("小狐狸配音时长为 0，请重试")

        # 小狐狸只接受无签名的公网直链：私有桶的预签名 URL 会在创建任务时被
        # 判为无效（errno=1「创建任务失败」，2026-11-13 实测）。这里把素材复制成
        # 临时公开副本，任务结束后立即删除，把公开窗口压到最短。
        lipsync_video_url, temp_public_key = self._prepare_lipsync_video(source["url"])
        try:
            lipsync_task = self.workai_service.submit_lipsync(lipsync_video_url, audio_url)
            result = self.workai_service.wait_task(
                "lipsync", lipsync_task, timeout=_WORKAI_LIPSYNC_TIMEOUT
            )
        finally:
            if temp_public_key:
                from internal.service.cos_service import CosService

                CosService.delete_public_temp_copy(temp_public_key)
        video_url = str(result.get("video_url") or "").strip()
        if not video_url:
            raise FailException("小狐狸对口型未返回视频地址")

        raw_video = workdir / "lipsync.mp4"
        self.workai_service.download(video_url, raw_video)
        video_only = workdir / "video_only.mp4"
        audio_only = workdir / "audio_only.m4a"
        self._extract_tracks(raw_video, video_only, audio_only)

        width, height = self._probe_display(video_only)
        cues: list[dict[str, Any]] = []
        if with_subtitles:
            srt_url = str(tts.get("srt_url") or "").strip()
            if srt_url:
                cues = self.workai_service.parse_srt(
                    self.workai_service.download_text(srt_url)
                )
            if not cues:
                cues = self._estimate_cues(script, duration)
        ass_path = workdir / "subtitles.ass"
        ass_path.write_text(
            render_ass(cues, width=width, height=height) if cues else "",
            encoding="utf-8",
        )

        final_path = workdir / "talking_final.mp4"
        self._compose_final(
            video_only=video_only,
            audio_only=audio_only,
            ass_path=ass_path,
            output=final_path,
            with_subtitles=with_subtitles and bool(cues),
            ai_label=ai_label,
            width=width,
            height=height,
            bgm_url=bgm_url,
        )

        return self._store_result(
            account=account,
            final_path=final_path,
            name=name,
            segments=1,
            provider="workai",
        )

    def _store_result(
        self,
        *,
        account: Any,
        final_path: Path,
        name: str,
        segments: int,
        provider: str,
    ) -> TalkingVideoResult:
        # 成品入库沿用 BailianVideoService.store_video：该方法只做知识库成品落库，
        # 与百炼通道无关（两个通道共用同一入库路径）。
        duration = self._probe_duration(final_path)
        stored = self.bailian_service.store_video(
            account=account,
            video_path=final_path,
            name=str(name or "").strip() or "口播视频",
        )
        artifact = stored.get("artifact") or {}
        url = str(artifact.get("url") or "") if isinstance(artifact, dict) else ""
        return TalkingVideoResult(
            ok=True,
            url=url,
            name=str(stored.get("name") or ""),
            document_id=str(stored.get("document_id") or ""),
            knowledge_base_id=str(stored.get("knowledge_base_id") or ""),
            duration_sec=round(float(duration), 2),
            segments=segments,
            provider=provider,
            artifact=artifact if isinstance(artifact, dict) else {},
        )

    def _extract_tracks(
        self, source: Path, video_target: Path, audio_target: Path
    ) -> None:
        """把对口型成片拆成纯视频/纯音频两轨，供统一的字幕/BGM 合成复用。"""
        self._run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(source),
                "-map", "0:v:0", "-an", "-c:v", "copy",
                str(video_target),
            ],
            timeout=300,
            action="提取口播画面",
        )
        self._run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(source),
                "-map", "0:a:0", "-vn", "-c:a", "aac", "-b:a", "128k",
                str(audio_target),
            ],
            timeout=300,
            action="提取口播音轨",
        )

    def _estimate_cues(self, script: str, duration: float) -> list[dict[str, Any]]:
        """无 SRT 时按字数比例估算字幕时间轴（仅兜底，优先用小狐狸返回的 SRT）。"""
        chunks = self._split_script(script)
        if not chunks or duration <= 0:
            return []
        total_chars = sum(len(chunk) for chunk in chunks) or 1
        cues: list[dict[str, Any]] = []
        cursor = 0.0
        for index, chunk in enumerate(chunks):
            end = (
                duration
                if index == len(chunks) - 1
                else cursor + duration * len(chunk) / total_chars
            )
            cues.append(
                {
                    "start": round(cursor, 3),
                    "end": round(end, 3),
                    "text": chunk,
                    "role": "subtitle",
                }
            )
            cursor = end
        return cues

    @staticmethod
    def _resolve_workai_voice(voice: str) -> str:
        """小狐狸音色：空值与历史默认 `alex` 落到系统默认男声；其余必须命中系统音色。"""
        requested = str(voice or "").strip()
        if not requested or requested == "alex":
            return _WORKAI_DEFAULT_VOICE
        if requested in _WORKAI_SYSTEM_VOICES:
            return requested
        raise ValidateErrorException(
            f"小狐狸不支持音色 {requested}；可选：{', '.join(_WORKAI_SYSTEM_VOICES)}"
        )

    # ------------------------------------------------------------------ #
    #  素材 / TTS
    # ------------------------------------------------------------------ #
    def _resolve_media(
        self, account: Any, entry_id: str, *, expect_exts: set[str] | None = None
    ) -> dict[str, Any]:
        from uuid import UUID

        try:
            entry_uuid = UUID(str(entry_id or "").strip())
        except (ValueError, TypeError, AttributeError):
            raise ValidateErrorException("素材 entry_id 无效（请用文件中心的文件）") from None
        access = self.file_center_service.resolve_file_access(account.id, entry_uuid)
        if expect_exts is not None and access.get("extension") not in expect_exts:
            raise ValidateErrorException(
                f"素材格式不支持：{access.get('extension') or '未知'}（需要 {'/'.join(sorted(expect_exts))}）"
            )
        if not str(access.get("url") or "").startswith("http"):
            raise ValidateErrorException("素材地址不可用（需要可公网访问的存储地址）")
        return access

    def _tts_bytes(self, text: str, voice: str) -> bytes:
        """合成一段语音；音色不被当前 TTS 模型接受时自动回退 alex（不打断整条口播）。"""
        requested = str(voice or "alex").strip() or "alex"
        candidates = [requested] if requested == "alex" else [requested, "alex"]
        last_error: Exception | None = None
        for candidate in candidates:
            try:
                return self._tts_bytes_once(text, candidate)
            except FailException as exc:
                last_error = exc
                logger.warning("TTS 音色 %s 合成失败，尝试回退：%s", candidate, exc)
        raise last_error or FailException("语音合成失败（TTS 返回空音频）")

    def _tts_bytes_once(self, text: str, voice: str) -> bytes:
        response = self.audio_service._create_tts_response(str(text), voice)
        payload = b"".join(response.iter_content(chunk_size=1024))
        if not payload:
            raise FailException("语音合成失败（TTS 返回空音频）")
        return payload

    # ------------------------------------------------------------------ #
    #  百炼口型驱动（提交 / 轮询 / 下载）
    # ------------------------------------------------------------------ #
    def _submit_segments(
        self,
        ref_video_url: str,
        audio_info: list[dict[str, Any]],
        aspect: str,
        resolution: str,
    ) -> list[str]:
        api_key = self.bailian_service._resolve_api_key()
        if not api_key:
            raise FailException("百炼凭证未配置（admin 工具凭证 DASHSCOPE_API_KEY）")

        def _submit(item: dict[str, Any]) -> str:
            return self._submit_segment(
                api_key, ref_video_url, item["path"], aspect, resolution
            )

        task_ids: list[str] = [""] * len(audio_info)
        with ThreadPoolExecutor(max_workers=_SUBMIT_CONCURRENCY) as pool:
            futures = {
                pool.submit(_submit, item): index
                for index, item in enumerate(audio_info)
            }
            for future in as_completed(futures):
                index = futures[future]
                task_ids[index] = future.result()
        return task_ids

    def _submit_segment(
        self,
        api_key: str,
        ref_video_url: str,
        audio_path: Path,
        aspect: str,
        resolution: str,
    ) -> str:
        command = [
            "bl", "video", "ref",
            "--prompt", "Video 1 speaks",
            "--ref-video", ref_video_url,
            "--video-voice", str(audio_path),
            "--ratio", aspect,
            "--resolution", resolution,
            "--duration", str(_SEGMENT_SECONDS),
            "--watermark", "false",
            "--async",
            "--api-key", api_key,
            "--output", "json",
        ]
        stdout = self._run(command, timeout=180, action="提交口播任务")
        try:
            task_id = str(json.loads(stdout).get("task_id") or "").strip()
        except ValueError:
            task_id = ""
        if not task_id:
            raise FailException(f"提交口播任务失败（未返回 task_id）：{stdout[:200]}")
        return task_id

    def _wait_tasks(self, task_ids: list[str]) -> None:
        api_key = self.bailian_service._resolve_api_key()
        pending = set(task_ids)
        deadline = time.time() + _POLL_TIMEOUT_SECONDS
        while pending:
            if time.time() > deadline:
                raise FailException(
                    f"口播生成超时（仍有 {len(pending)} 段未完成），请稍后重试"
                )
            time.sleep(_POLL_INTERVAL_SECONDS)
            for task_id in list(pending):
                status = self._query_status(api_key, task_id)
                if status in {"succeeded", "success"}:
                    pending.discard(task_id)
                elif status in {"failed", "canceled", "cancelled"}:
                    raise FailException(f"口播片段生成失败（task={task_id}）")
        logger.info("口播片段全部生成完成 segments=%s", len(task_ids))

    def _query_status(self, api_key: str, task_id: str) -> str:
        command = [
            "bl", "video", "task", "get",
            "--task-id", task_id,
            "--api-key", api_key,
            "--output", "json",
        ]
        stdout = self._run(command, timeout=60, action="查询口播任务")
        try:
            payload = json.loads(stdout)
        except ValueError:
            return ""
        return str(payload.get("task_status") or "").strip().lower()

    def _download_segment(self, task_id: str, target: Path) -> None:
        api_key = self.bailian_service._resolve_api_key()
        command = [
            "bl", "video", "download",
            "--task-id", task_id,
            "--out", str(target),
            "--api-key", api_key,
        ]
        self._run(command, timeout=600, action="下载口播片段")
        if not target.is_file() or target.stat().st_size <= 0:
            raise FailException("口播片段下载失败（文件为空）")

    # ------------------------------------------------------------------ #
    #  ffmpeg：裁剪 / 拼接 / 合成
    # ------------------------------------------------------------------ #
    def _trim_segment(self, source: Path, target: Path, duration: float) -> None:
        command = [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(source),
            "-t", f"{max(duration, 0.4):.3f}",
            "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-r", "30",
            str(target),
        ]
        self._run(command, timeout=300, action="裁剪口播片段")

    def _concat_videos(self, paths: list[Path], target: Path) -> None:
        list_file = target.parent / "video_list.txt"
        list_file.write_text(
            "".join(f"file '{path.as_posix()}'\n" for path in paths), encoding="utf-8"
        )
        command = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-c", "copy",
            str(target),
        ]
        self._run(command, timeout=600, action="拼接口播视频")

    def _concat_audio(self, paths: list[Path], target: Path) -> None:
        list_file = target.parent / "audio_list.txt"
        list_file.write_text(
            "".join(f"file '{path.as_posix()}'\n" for path in paths), encoding="utf-8"
        )
        command = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-c:a", "aac", "-b:a", "128k",
            str(target),
        ]
        self._run(command, timeout=300, action="拼接口播音轨")

    def _compose_final(
        self,
        *,
        video_only: Path,
        audio_only: Path,
        ass_path: Path,
        output: Path,
        with_subtitles: bool,
        ai_label: bool,
        width: int,
        height: int,
        bgm_url: str,
    ) -> None:
        filters: list[str] = []
        if with_subtitles:
            filters.append(f"subtitles={_escape_subtitle_path(str(ass_path))}")
        if ai_label:
            font_path = self._font_path()
            font_arg = (
                f"fontfile={_escape_subtitle_path(font_path)}"
                if font_path
                else "font='Noto Sans CJK SC'"
            )
            label_size = max(20, int(round(height * 0.024)))
            filters.append(
                f"drawtext={font_arg}:text='{_AI_LABEL_TEXT}':"
                f"fontcolor=white@0.55:fontsize={label_size}:"
                f"x=w-tw-20:y=h-th-20"
            )
        video_chain = ",".join(filters) if filters else "null"

        command = ["ffmpeg", "-y", "-v", "error", "-i", str(video_only), "-i", str(audio_only)]
        if bgm_url:
            command += ["-stream_loop", "-1", "-i", bgm_url]
            filter_complex = (
                f"[0:v]{video_chain}[vout];"
                "[1:a]volume=1.0[voice];"
                "[2:a]volume=0.22[bgm];"
                "[voice][bgm]amix=inputs=2:duration=first:dropout_transition=0[aout]"
            )
        else:
            filter_complex = f"[0:v]{video_chain}[vout];[1:a]anull[aout]"

        command += [
            "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            "-shortest",
            str(output),
        ]
        self._run(command, timeout=900, action="合成口播视频")

    # ------------------------------------------------------------------ #
    #  工具函数
    # ------------------------------------------------------------------ #
    def _build_cues(self, audio_info: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cues: list[dict[str, Any]] = []
        cursor = 0.0
        for item in audio_info:
            duration = float(item["duration"])
            cues.append(
                {
                    "start": round(cursor, 3),
                    "end": round(cursor + duration, 3),
                    "text": item["text"],
                    "role": "subtitle",
                }
            )
            cursor += duration
        return cues

    @staticmethod
    def _split_script(script: str) -> list[str]:
        """按中文标点切句并合并到 ≤ ``_MAX_SEGMENT_CHARS`` 字（超长句硬切）。"""
        text = re.sub(r"\s+", "", str(script or ""))
        if not text:
            return []
        sentences = re.split(r"(?<=[。！？；!?;])", text)
        segments: list[str] = []
        current = ""
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
            while len(sentence) > _MAX_SEGMENT_CHARS:
                if current:
                    segments.append(current)
                    current = ""
                segments.append(sentence[:_MAX_SEGMENT_CHARS])
                sentence = sentence[_MAX_SEGMENT_CHARS:]
            if not sentence:
                continue
            if len(current) + len(sentence) <= _MAX_SEGMENT_CHARS:
                current += sentence
            else:
                if current:
                    segments.append(current)
                current = sentence
        if current:
            segments.append(current)
        return segments

    @staticmethod
    def _probe_duration(path: Path) -> float:
        output = TalkingVideoService._run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            timeout=60,
            action="读取时长",
        )
        try:
            return float(str(output).strip().splitlines()[-1])
        except (ValueError, IndexError):
            return 0.0

    @staticmethod
    def _probe_display(path: Path) -> tuple[int, int]:
        output = TalkingVideoService._run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "csv=s=x:p=0",
                str(path),
            ],
            timeout=60,
            action="读取分辨率",
        )
        match = re.search(r"(\d+)x(\d+)", str(output))
        if match:
            return int(match.group(1)), int(match.group(2))
        return 720, 1280

    @staticmethod
    def _font_path() -> str:
        try:
            result = subprocess.run(
                ["fc-match", "-f", "%{file}", "Noto Sans CJK SC"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            path = (result.stdout or "").strip()
            return path if path and os.path.isfile(path) else ""
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _run(command: list[str], *, timeout: int, action: str) -> str:
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=timeout
            )
        except FileNotFoundError:
            raise FailException(f"{action}失败：缺少可执行文件 {command[0]}") from None
        except subprocess.TimeoutExpired:
            raise FailException(f"{action}超时（{timeout}s）") from None
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[:300]
            logger.warning("%s失败 rc=%s detail=%s", action, result.returncode, detail)
            raise FailException(f"{action}失败：{detail}")
        return result.stdout or ""
