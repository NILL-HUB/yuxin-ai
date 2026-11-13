"""小狐狸（WorkAI）数字人 API 客户端。

接口来源：https://apidoc.workai.cc（2026-10-21 对接）
- `POST /api/v1/tts`            文本转语音（异步，任务类型 `tts`）
- `POST /api/v1/lipsync`        视频对口型（异步，任务类型 `lipsync`）
- `POST /api/v1/getTaskDetail`  查询任务详情（`type` + `task_id`）
- `POST /api/v1/getBalance`     查询账户余额

鉴权：`Authorization: <小狐狸接口key>`。凭证走 admin 内置工具凭证
`WORKAI_API_KEY`（DB 加密优先、env 兜底）；服务地址默认 `https://api.workai.cc`，
可用 `WORKAI_API_BASE` 覆盖。

任务结果文件仅短暂留存：拿到 `audio_url` / `video_url` 后必须立即转存。
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any

import requests

from internal.exception import FailException
from internal.service.tool_credential_resolver import get_tool_credential, get_tool_setting

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.workai.cc"
DEFAULT_VOICE = "yunxuan"

# 系统内置音色（doc: 7453248m0）；克隆音色（voice_type=custom）暂未纳入本系统。
SYSTEM_VOICES: dict[str, str] = {
    "yunxuan": "云轩（男声·普通话）",
    "yunfeng": "云峰（男声·普通话）",
    "yunfei": "云飞（男声·普通话）",
    "yunlong": "云龙（男声·普通话）",
    "xiaoling": "小玲（女声·普通话）",
    "xiaoying": "小英（女声·普通话）",
    "xiaoning": "小宁（女声·东北话）",
    "aria": "Aria（女声·英语）",
    "ana": "Ana（女声·英语）",
    "christopher": "Christopher（男声·英语）",
    "tom": "Tom（男声·英语）",
    "guy": "Guy（男声·英语）",
    "jenny": "Jenny（女声·英语）",
    "michelle": "Michelle（女声·英语）",
    "roger": "Roger（男声·英语）",
    "steffan": "Steffan（男声·英语）",
}

_MAX_TTS_CHARS = 2000
TTS_TIMEOUT_SECONDS = 900
LIPSYNC_TIMEOUT_SECONDS = 1800
_POLL_INTERVAL_SECONDS = 5
_SRT_TIME = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*"
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)


class WorkAIService:
    """小狐狸 API 的薄客户端：提交、轮询、下载与错误归一。"""

    def __init__(self) -> None:
        # 延迟创建 Session：便于 injector 无参构造，也便于单测替换。
        self._session: requests.Session | None = None

    @property
    def session(self) -> requests.Session:
        if self._session is None:
            self._session = requests.Session()
        return self._session

    # ------------------------------------------------------------------ #
    #  凭证 / 配置
    # ------------------------------------------------------------------ #
    @staticmethod
    def resolve_api_key() -> str:
        return get_tool_credential("WORKAI_API_KEY")

    @classmethod
    def is_configured(cls) -> bool:
        return bool(cls.resolve_api_key())

    @staticmethod
    def _base_url() -> str:
        return get_tool_setting("WORKAI_API_BASE", default=DEFAULT_BASE_URL).rstrip("/")

    # ------------------------------------------------------------------ #
    #  HTTP
    # ------------------------------------------------------------------ #
    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        api_key = self.resolve_api_key()
        if not api_key:
            raise FailException(
                "小狐狸凭证未配置（请在管理后台「内置工具-凭证」配置 WORKAI_API_KEY）"
            )
        url = f"{self._base_url()}{path}"
        try:
            response = self.session.post(
                url,
                json=payload,
                headers={
                    "Authorization": api_key,
                    "Content-Type": "application/json",
                },
                timeout=60,
            )
        except requests.RequestException as exc:
            raise FailException(f"小狐狸接口请求失败：{exc}") from None

        try:
            body = response.json()
        except ValueError:
            raise FailException(
                f"小狐狸接口返回非 JSON（HTTP {response.status_code}）"
            ) from None
        if not isinstance(body, dict):
            raise FailException("小狐狸接口返回格式异常")

        message = str(body.get("message") or "").strip()
        if response.status_code >= 400:
            raise FailException(
                f"小狐狸接口 HTTP {response.status_code}：{message or '请求失败'}"
            )
        if int(body.get("errno") or 0) != 0:
            if "auth" in message.lower():
                raise FailException("小狐狸鉴权失败，请检查 WORKAI_API_KEY 是否正确")
            raise FailException(f"小狐狸接口失败：{message or '未知错误'}")

        data = body.get("data")
        return data if isinstance(data, dict) else {}

    def get_balance(self) -> int:
        """查询账户余额（单位：点）。"""
        data = self._post("/api/v1/getBalance", {})
        try:
            return int(data.get("balance") or 0)
        except (TypeError, ValueError):
            return 0

    # ------------------------------------------------------------------ #
    #  任务提交 / 轮询
    # ------------------------------------------------------------------ #
    def submit_tts(
        self,
        text: str,
        voice_id: str = DEFAULT_VOICE,
        *,
        lang: str = "zh-cn",
        speed: float = 1.0,
    ) -> str:
        content = str(text or "").strip()
        if not content:
            raise FailException("语音合成文本不能为空")
        if len(content) > _MAX_TTS_CHARS:
            raise FailException(
                f"语音合成文本过长（{len(content)} 字），小狐狸单次上限 {_MAX_TTS_CHARS} 字"
            )
        voice = str(voice_id or DEFAULT_VOICE).strip()
        if voice not in SYSTEM_VOICES:
            raise FailException(f"不支持的小狐狸系统音色：{voice}")
        data = self._post(
            "/api/v1/tts",
            {
                "text": content,
                "voice_type": "public",
                "voice_id": voice,
                "lang": str(lang or "zh-cn").strip() or "zh-cn",
                "speed": max(0.5, min(2.0, float(speed or 1.0))),
            },
        )
        task_id = str(data.get("task_id") or "").strip()
        if not task_id:
            raise FailException("小狐狸语音合成未返回 task_id")
        return task_id

    def submit_lipsync(self, video_url: str, audio_url: str) -> str:
        video = str(video_url or "").strip()
        audio = str(audio_url or "").strip()
        if not video.startswith("http") or not audio.startswith("http"):
            raise FailException("小狐狸对口型需要可公网访问的视频与音频 URL")
        try:
            data = self._post(
                "/api/v1/lipsync", {"video_url": video, "audio_url": audio}
            )
        except FailException as exc:
            if "创建任务失败" in str(exc):
                raise FailException(
                    "小狐狸无法创建对口型任务：视频/音频地址需公网可直接访问"
                    "（不要使用带签名的临时链接），视频需为常见格式且小于 300M、音频需大于 2 秒"
                ) from None
            raise
        task_id = str(data.get("task_id") or "").strip()
        if not task_id:
            raise FailException("小狐狸对口型未返回 task_id")
        return task_id

    def get_task_detail(self, task_type: str, task_id: str) -> dict[str, Any]:
        return self._post(
            "/api/v1/getTaskDetail",
            {"type": str(task_type or "").strip(), "task_id": str(task_id or "").strip()},
        )

    def wait_task(
        self,
        task_type: str,
        task_id: str,
        *,
        timeout: int,
        interval: int = _POLL_INTERVAL_SECONDS,
    ) -> dict[str, Any]:
        """轮询任务直到成功；`status=1` 成功、`2` 失败。超时抛 FailException。"""
        deadline = time.time() + max(1, int(timeout))
        while True:
            data = self.get_task_detail(task_type, task_id)
            status = _status_code(data.get("status"))
            if status == 1:
                return data
            if status == 2:
                reason = str(data.get("fail_reason") or data.get("message") or "").strip()
                raise FailException(
                    f"小狐狸任务失败（{task_type}/{task_id}）：{reason or '未返回原因'}"
                )
            if time.time() >= deadline:
                raise FailException(
                    f"小狐狸任务超时（{task_type}/{task_id}，{timeout}s）"
                )
            time.sleep(max(1, int(interval)))

    # ------------------------------------------------------------------ #
    #  下载 / 字幕
    # ------------------------------------------------------------------ #
    def download(self, url: str, target: Path) -> Path:
        link = str(url or "").strip()
        if not link.startswith("http"):
            raise FailException("小狐狸结果地址无效")
        try:
            with self.session.get(link, stream=True, timeout=600) as response:
                response.raise_for_status()
                with target.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=1024 * 256):
                        if chunk:
                            handle.write(chunk)
        except requests.RequestException as exc:
            raise FailException(f"下载小狐狸结果失败：{exc}") from None
        if not target.is_file() or target.stat().st_size <= 0:
            raise FailException("下载小狐狸结果失败（文件为空）")
        return target

    def download_text(self, url: str) -> str:
        link = str(url or "").strip()
        if not link.startswith("http"):
            return ""
        try:
            response = self.session.get(link, timeout=60)
            response.raise_for_status()
            return response.text or ""
        except requests.RequestException as exc:
            logger.warning("下载小狐狸字幕失败 url=%s error=%s", link, exc)
            return ""

    @staticmethod
    def parse_srt(content: str) -> list[dict[str, Any]]:
        """把 SRT 解析成 `render_ass` 需要的 cue 列表；非法块跳过。"""
        text = str(content or "").lstrip("\ufeff").replace("\r\n", "\n")
        cues: list[dict[str, Any]] = []
        for block in re.split(r"\n\s*\n", text.strip()):
            lines = [line.strip() for line in block.splitlines() if line.strip()]
            if not lines:
                continue
            time_index = 0
            if lines[0].isdigit():
                time_index = 1
            if time_index >= len(lines):
                continue
            match = _SRT_TIME.search(lines[time_index])
            if match is None:
                continue
            start = _srt_seconds(*match.groups()[:4])
            end = _srt_seconds(*match.groups()[4:])
            subtitle = " ".join(lines[time_index + 1 :]).strip()
            subtitle = re.sub(r"<[^>]+>", "", subtitle).strip()
            if not subtitle or end <= start:
                continue
            cues.append(
                {
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "text": subtitle,
                    "role": "subtitle",
                }
            )
        return cues


def _status_code(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip().lower()
    if text.isdigit():
        return int(text)
    if text in {"success", "succeeded", "done", "completed"}:
        return 1
    if text in {"failed", "failure", "error"}:
        return 2
    return 0


def _srt_seconds(hour: str, minute: str, second: str, millis: str) -> float:
    return (
        int(hour) * 3600
        + int(minute) * 60
        + int(second)
        + int(millis.ljust(3, "0")[:3]) / 1000.0
    )
