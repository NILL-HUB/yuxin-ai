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

from injector import inject

from internal.core.video.ffmpeg_edit import _escape_subtitle_path
from internal.core.video.ffmpeg_finish import render_ass
from internal.exception import FailException, ValidateErrorException
from internal.service.audio_service import AudioService
from internal.service.bailian_video_service import BailianVideoService
from internal.service.file_center_service import FileCenterService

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

    # ------------------------------------------------------------------ #
    #  主流程
    # ------------------------------------------------------------------ #
    def generate(
        self,
        account: Any,
        *,
        script: str,
        source_entry_id: str,
        voice: str = "alex",
        aspect: str = "9:16",
        resolution: str = "720P",
        bgm_entry_id: str = "",
        with_subtitles: bool = True,
        ai_label: bool = True,
        name: str = "",
    ) -> TalkingVideoResult:
        """用用户视频素材 + 文稿生成口播视频（同步阻塞；由 Celery 任务调用）。"""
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

        source = self._resolve_media(account, source_entry_id, expect_exts=_VIDEO_EXTS)
        bgm_url = ""
        if str(bgm_entry_id or "").strip():
            bgm_url = self._resolve_media(account, bgm_entry_id).get("url") or ""

        segments = self._split_script(normalized_script)
        if not segments:
            raise ValidateErrorException("文稿切分后为空，请补充内容")
        if len(segments) > _MAX_SEGMENTS:
            raise ValidateErrorException(
                f"文稿切分后共 {len(segments)} 段，超过上限 {_MAX_SEGMENTS} 段；请精简文稿"
            )

        workdir = Path(tempfile.mkdtemp(prefix="talking-video-"))
        try:
            audio_info: list[dict[str, Any]] = []
            for index, text in enumerate(segments):
                audio_path = workdir / f"seg_{index:02d}.mp3"
                audio_path.write_bytes(self._tts_bytes(text, voice))
                duration = self._probe_duration(audio_path)
                if duration <= 0:
                    raise FailException(f"第 {index + 1} 段语音时长为 0，请重试")
                audio_info.append(
                    {"text": text, "path": audio_path, "duration": duration}
                )

            task_ids = self._submit_segments(
                source["url"], audio_info, normalized_aspect, normalized_resolution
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
                with_subtitles=bool(with_subtitles),
                ai_label=bool(ai_label),
                width=width,
                height=height,
                bgm_url=bgm_url,
            )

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
                segments=len(segments),
                artifact=artifact if isinstance(artifact, dict) else {},
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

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
